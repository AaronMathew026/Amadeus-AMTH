"""Follow-up tools: the agent schedules its own check-ins (see followups.py).

add_followup writes one down with a time; the heartbeat raises it when it is
due. resolve_followup closes one, or moves it. The open ones are listed in the
system prompt with their ids, so there is no separate list tool.
"""

import functools

from .. import followups


def _tool(fn):
    """Same contract as the other tool modules: always a string back."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ValueError as e:
            return f"Error: {e}"
        except Exception as e:
            return f"Error: {fn.__name__} failed: {e}"

    return wrapper


@_tool
def add_followup(what: str, due: str) -> str:
    print(f"[followup] add_followup: {what!r} due {due!r}")
    item = followups.add(what, due)
    return f"Follow-up scheduled: {followups.describe(item)}. A heartbeat will hand it to you then."


@_tool
def resolve_followup(id: str, outcome: str = "", reschedule_to: str = "", drop: bool = False) -> str:
    print(f"[followup] resolve_followup: {id} (reschedule_to={reschedule_to!r}, drop={drop})")
    item = followups.resolve(id, outcome, reschedule_to, status="dropped" if drop else "done")
    if reschedule_to:
        return f"Moved: {followups.describe(item)}."
    return f"Follow-up {item['id']} {'dropped' if drop else 'closed'}."


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "add_followup",
            "description": (
                "Schedule a check-in with the user for later. When they mention "
                "something with a time attached that you'd want to ask about "
                "afterwards (an interview, an exam, a deadline, a trip, a bug "
                "they're fixing tonight), add one for just after it. A heartbeat "
                "hands it back to you when it's due."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "what": {
                        "type": "string",
                        "description": "What to follow up on, self-contained, e.g. 'Ask how the Google interview went'.",
                    },
                    "due": {
                        "type": "string",
                        "description": "When, in the user's local time: 'YYYY-MM-DD HH:MM' (or 'YYYY-MM-DD' for 09:00).",
                    },
                },
                "required": ["what", "due"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_followup",
            "description": (
                "Close a follow-up once you've checked in (or it no longer matters), "
                "or move it to a new time. Ids are in the follow-up list in your "
                "instructions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "The follow-up's id."},
                    "outcome": {"type": "string", "description": "What came of it, in a few words. Optional."},
                    "reschedule_to": {
                        "type": "string",
                        "description": "A new time, 'YYYY-MM-DD HH:MM', to move it instead of closing it.",
                    },
                    "drop": {"type": "boolean", "description": "True if it no longer matters, rather than done."},
                },
                "required": ["id"],
            },
        },
    },
]

FUNCTIONS = {"add_followup": add_followup, "resolve_followup": resolve_followup}
