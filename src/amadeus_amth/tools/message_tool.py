"""Message tool: lets the model start a conversation instead of waiting for one.

send_message posts into the user's chat right now (see outreach.py for where it
goes). Mostly used from heartbeats; in an ordinary chat the reply itself is
already the message.

Quiet hours are enforced here rather than left to the prompt: overnight only
an urgent message gets through, and everything else waits for the morning
brief.
"""

import functools
import os

from .. import outreach
from ..heartbeat import local_now

# "23-7": from 23:00 until 07:00 in the user's time (heartbeat.TIMEZONE).
# Set QUIET_HOURS= (blank) to switch quiet hours off.
QUIET_HOURS = os.getenv("QUIET_HOURS", "23-7").strip()


def _quiet_now() -> bool:
    if not QUIET_HOURS:
        return False
    start, end = (int(h) for h in QUIET_HOURS.split("-"))
    hour = local_now().hour
    if start > end:  # runs past midnight
        return hour >= start or hour < end
    return start <= hour < end


def _tool(fn):
    """Same contract as the other tool modules: always a string back."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            return f"Error: {fn.__name__} failed: {e}"

    return wrapper


@_tool
def send_message(message: str, urgent: bool = False) -> str:
    print(f"[message] send_message (urgent={urgent}): {message[:80]!r}")
    if not message.strip():
        return "Error: the message is empty."
    if _quiet_now() and not urgent:
        return (
            f"Not sent: it's quiet hours ({QUIET_HOURS.replace('-', ':00 to ')}:00). "
            "Keep it for the morning brief, or resend with urgent=true if they "
            "really need it now."
        )
    return outreach.post(message, urgent=urgent)


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "send_message",
            "description": (
                "Message the user first: posts into their chat right now, live if "
                "they have it open and as a phone notification if not. For things "
                "they'd want to hear without asking: a deadline while there's still time "
                "to act, something you finished or found, a follow-up on something "
                "they told you. Write it like a text: short, one point. Not for "
                "replying to their message (your reply already does that) and never "
                "the same point twice."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "message": {"type": "string", "description": "What to say, as you'd text it."},
                    "urgent": {
                        "type": "boolean",
                        "description": "Only if they must see it now: overrides quiet hours and pings at high priority.",
                    },
                },
                "required": ["message"],
            },
        },
    }
]

FUNCTIONS = {"send_message": send_message}
