"""Scheduling tools: how the agent does things later, on its own.

  * schedule      book a task: once at a time, once in N minutes, or every N
                  minutes until cancelled (followups.py stores them; the
                  heartbeat runs each as a full beat when it falls due);
  * cancel        stop one;
  * set_heartbeat change how often the general heartbeat wakes.

set_heartbeat acts on the agent's Heartbeat instance, so FUNCTIONS is built by
build_functions(heartbeat), like memory_tool. When the settings panel has
switched off "Amadeus may change its own heartbeat", set_heartbeat doesn't
apply the change: it becomes a request that the user is messaged about and
can apply or dismiss in Settings.
"""

import functools
from datetime import timedelta

from .. import followups
from ..clock import local_now, stamp
from ..heartbeat import AGENT_MIN_INTERVAL, MAX_INTERVAL, Heartbeat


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
def schedule(task: str, at: str = "", in_minutes: int = 0, every_minutes: int = 0) -> str:
    print(f"[schedule] {task!r} at={at!r} in={in_minutes} every={every_minutes}")
    in_minutes, every_minutes = int(in_minutes or 0), int(every_minutes or 0)
    if every_minutes and not AGENT_MIN_INTERVAL <= every_minutes <= MAX_INTERVAL:
        return f"Error: every_minutes must be between {AGENT_MIN_INTERVAL} and {MAX_INTERVAL}."
    if at and in_minutes:
        return "Error: give at or in_minutes, not both."
    if at:
        due = followups.parse_due(at)
    elif in_minutes > 0:
        due = local_now() + timedelta(minutes=in_minutes)
    elif every_minutes:
        due = local_now() + timedelta(minutes=every_minutes)
    else:
        return "Error: say when: at, in_minutes or every_minutes."
    item = followups.add(task, due, every=every_minutes or None)
    repeat = f", then every {every_minutes} min until you cancel it" if every_minutes else ""
    return f"Scheduled [{item['id']}]: first run {stamp(due)}{repeat}. It runs as a heartbeat with your task read back."


@_tool
def cancel(id: str) -> str:
    print(f"[schedule] cancel {id}")
    item = followups.resolve(id, status="dropped")
    return f"Cancelled [{item['id']}]: {item['what']}"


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

    return {"set_heartbeat": set_heartbeat, "schedule": schedule, "cancel": cancel}


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "schedule",
            "description": (
                "Do something later, on your own. Once at a time (a check-in "
                "after their interview), once in N minutes (see if the build "
                "finished), or every N minutes until you cancel it: watching "
                "a terminal, liaising with a Claude Code session in tmux, "
                "anything the user says to do 'every N minutes', 'keep an eye "
                "on' or 'until I say stop'. Each run is a full heartbeat with "
                "your tools, quiet hours included; a repeating task is handed "
                "what its last run did. Booked tasks are listed in your "
                "instructions with their ids."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": (
                            "What to do, self-contained: which session, file or "
                            "person, the goal, and when to message the user (e.g. "
                            "'Read tmux session cc; if Claude is waiting, answer "
                            "or steer it towards a production-ready build; "
                            "send_message only on real progress or a question "
                            "for the user')."
                        ),
                    },
                    "at": {
                        "type": "string",
                        "description": "When, in the user's local time: 'YYYY-MM-DD HH:MM'. Also the first run of a repeating task.",
                    },
                    "in_minutes": {"type": "integer", "description": "Or: minutes from now."},
                    "every_minutes": {
                        "type": "integer",
                        "description": f"Repeat every N minutes ({AGENT_MIN_INTERVAL}-{MAX_INTERVAL}) until cancelled.",
                    },
                },
                "required": ["task"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel",
            "description": "Cancel a scheduled task: the user said stop, the job is done, or it no longer matters.",
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "The task's id."}},
                "required": ["id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_heartbeat",
            "description": (
                "Change how often your general heartbeat wakes you to look "
                "around: faster on a busy day, slower overnight. For a specific "
                "job at a time or on repeat, use schedule instead. If you're not "
                "allowed to change it yourself, this sends the user the request."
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
]
