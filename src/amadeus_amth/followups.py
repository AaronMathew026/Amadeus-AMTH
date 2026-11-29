"""Follow-ups: things the agent has promised itself to check in about, with a time.

"How did the interview go?" used to depend on the model happening to remember
the interview on the right heartbeat. Now, when the user mentions something
with a time attached, the agent writes it down here (tools/followup_tool.py):

    {"id", "what", "due", "created", "status", "surfaced", "outcome"}

The heartbeat wakes at the next due time (heartbeat.py), hands the due ones to
the agent on that beat, and marks them surfaced so the same follow-up is not
raised beat after beat. The agent closes or reschedules each with
resolve_followup. Open follow-ups are also listed in the system prompt, so a
chat can mention them too.

Stored as JSON in workspace/state/followups.json. Tools run in worker threads,
hence the lock.
"""

import json
import secrets
import threading
from datetime import datetime, timedelta

from .clock import coerce, local_now, stamp
from .tools.workspace_tool import WORKSPACE_ROOT

PATH = WORKSPACE_ROOT / "state" / "followups.json"

# Closed follow-ups are kept this long, for the dashboard, then dropped.
KEEP_CLOSED = timedelta(days=30)
# How many open ones go into the system prompt.
PROMPT_LIMIT = 10

_lock = threading.Lock()

# Called after any change, from whatever thread made it. The heartbeat sets it
# so a new follow-up due before the next beat wakes the loop to re-plan.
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


def add(what: str, due: str) -> dict:
    what = what.strip()
    if not what:
        raise ValueError("say what to follow up on.")
    when = parse_due(due)
    item = {
        "id": secrets.token_hex(3),
        "what": what,
        "due": when.isoformat(timespec="minutes"),
        "created": local_now().isoformat(timespec="minutes"),
        "status": "open",
        "surfaced": None,
        "outcome": "",
    }
    with _lock:
        items = _load()
        items.append(item)
        _save(items)
    _changed()
    return item


def resolve(item_id: str, outcome: str = "", reschedule_to: str = "", status: str = "done") -> dict:
    """Close a follow-up (done, or dropped), or move it to a new time."""
    with _lock:
        items = _load()
        item = next((i for i in items if i["id"] == item_id.strip()), None)
        if item is None:
            raise ValueError(f"there is no follow-up with id '{item_id}'.")
        if reschedule_to:
            item["due"] = parse_due(reschedule_to).isoformat(timespec="minutes")
            item["surfaced"] = None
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
    """Open follow-ups whose time has come and that no beat has raised yet."""
    now = now or local_now()
    return [i for i in open_items() if not i.get("surfaced") and _due(i) <= now]


def mark_surfaced(ids: list[str]):
    if not ids:
        return
    with _lock:
        items = _load()
        for item in items:
            if item["id"] in ids:
                item["surfaced"] = local_now().isoformat(timespec="minutes")
        _save(items)


def next_due() -> datetime | None:
    """The earliest due time among follow-ups no beat has raised yet."""
    times = [_due(i) for i in open_items() if not i.get("surfaced")]
    return min(times) if times else None


def describe(item: dict) -> str:
    return f"[{item['id']}] due {stamp(_due(item))}: {item['what']}"


def prompt_section() -> str:
    items = open_items()
    if not items:
        return ""
    lines = [describe(i) for i in items[:PROMPT_LIMIT]]
    if len(items) > PROMPT_LIMIT:
        lines.append(f"(+{len(items) - PROMPT_LIMIT} more)")
    return (
        "Open follow-ups you've scheduled (add_followup / resolve_followup):\n"
        + "\n".join(f"- {line}" for line in lines)
    )
