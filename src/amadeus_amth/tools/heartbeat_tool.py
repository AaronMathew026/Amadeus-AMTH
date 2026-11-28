"""Heartbeat tools: let the model pace its own heartbeat.

set_heartbeat changes how often it wakes; wake_me_in asks for one early beat
("check the build in 20 minutes"). Both act on the agent's Heartbeat
instance, so FUNCTIONS is built by build_functions(heartbeat), like
memory_tool.

When the settings panel has switched off "Amadeus may change its own
heartbeat", set_heartbeat doesn't apply the change: it becomes a request that
the user is messaged about and can apply or dismiss in Settings.
"""

import functools

from ..heartbeat import AGENT_MIN_INTERVAL, MAX_INTERVAL, Heartbeat


def _tool(fn):
    """Same contract as the other tool modules: always a string back."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            return f"Error: {fn.__name__} failed: {e}"

    return wrapper


def build_functions(heartbeat: Heartbeat) -> dict:

    @_tool
    def set_heartbeat(minutes: int, reason: str) -> str:
        print(f"[heartbeat] set_heartbeat: {minutes} min ({reason!r})")
        if not AGENT_MIN_INTERVAL <= minutes <= MAX_INTERVAL:
            return f"Error: minutes must be between {AGENT_MIN_INTERVAL} and {MAX_INTERVAL}."
        if minutes == heartbeat.interval:
            return f"Your heartbeat is already every {minutes} minutes."
        if not heartbeat.agent_can_adjust:
            delivery = heartbeat.request_interval(minutes, reason)
            return (
                "You aren't allowed to change your own heartbeat right now, so it "
                f"went to the user as a request they can apply in Settings. {delivery}"
            )
        heartbeat.set_interval(minutes, by="Amadeus", reason=reason)
        return f"Heartbeat set to every {minutes} minutes; next beat at {heartbeat.next_beat_at:%H:%M}."

    @_tool
    def wake_me_in(minutes: int, reason: str) -> str:
        print(f"[heartbeat] wake_me_in: {minutes} min ({reason!r})")
        if not 1 <= minutes <= MAX_INTERVAL:
            return f"Error: minutes must be between 1 and {MAX_INTERVAL}."
        heartbeat.wake_in(minutes, reason)
        return (
            f"You'll get a beat by {heartbeat.next_beat_at:%H:%M}, with your "
            "reason read back to you. Your regular interval is unchanged."
        )

    return {"set_heartbeat": set_heartbeat, "wake_me_in": wake_me_in}


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "set_heartbeat",
            "description": (
                "Change how often your heartbeat wakes you, from now on. Beat more "
                "often while something needs watching (a busy day, a pending reply, "
                "a deadline tonight) and less often when nothing will change "
                "(overnight, a quiet weekend). If you're not allowed to change it "
                "yourself, this sends the user the request instead."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "minutes": {
                        "type": "integer",
                        "description": f"Minutes between beats, {AGENT_MIN_INTERVAL} to {MAX_INTERVAL}.",
                    },
                    "reason": {
                        "type": "string",
                        "description": "One sentence on why. Shown to the user in Settings.",
                    },
                },
                "required": ["minutes", "reason"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "wake_me_in",
            "description": (
                "Schedule one extra beat, for when you need to check back on "
                "something at a particular time (a build, a reply you're "
                "expecting, a reminder before an event). Your regular interval "
                "stays as it is."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "minutes": {"type": "integer", "description": "How many minutes from now."},
                    "reason": {
                        "type": "string",
                        "description": "What to check. It's read back to you on that beat.",
                    },
                },
                "required": ["minutes", "reason"],
            },
        },
    },
]
