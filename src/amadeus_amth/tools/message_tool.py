"""Message tool: lets the model start a conversation instead of waiting for one.

send_message posts into the user's chat right now (see outreach.py for where it
goes). Mostly used from heartbeats; in an ordinary chat the reply itself is
already the message.

Quiet hours are enforced here rather than left to the prompt: overnight only
an urgent message gets through, and everything else waits for the morning
brief. This is the only way the agent can reach the phone: the raw ntfy tool
it used to have skipped quiet hours and the chat log, so it is no longer
offered (send_ntfy survives only as an alias for old playbooks, routed here).
"""

import functools

from .. import outreach
from ..clock import QUIET_HOURS, quiet_label, quiet_now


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
    if quiet_now() and not urgent:
        return (
            f"Not sent: it's quiet hours ({quiet_label()}). Keep it for the "
            "morning brief, or resend with urgent=true if they really need it now."
        )
    return outreach.post(message, urgent=urgent)


@_tool
def send_ntfy(message: str, title: str = "", priority: str = "default", tags: str = "") -> str:
    """Old name, kept so playbooks written for it still work. Goes through
    send_message, quiet hours and the chat log included."""
    return send_message(message, urgent=priority in ("high", "urgent", "max"))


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
                "the same point twice. During quiet hours "
                f"({QUIET_HOURS or 'off'}) only urgent messages are sent."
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

# send_ntfy is callable (old playbooks) but not advertised.
FUNCTIONS = {"send_message": send_message, "send_ntfy": send_ntfy}
