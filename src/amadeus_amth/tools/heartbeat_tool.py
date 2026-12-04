"""Heartbeat tools: let the model pace its own heartbeat.

set_heartbeat changes how often it wakes; wake_me_in asks for one early beat
("check the build in 20 minutes"); watch_every books a beat every N minutes
until stop_watch ("keep checking the Claude session until I say stop"). Both act on the agent's Heartbeat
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
    def watch_every(minutes: int, task: str) -> str:
        print(f"[heartbeat] watch_every: {minutes} min ({task!r})")
        if not AGENT_MIN_INTERVAL <= minutes <= MAX_INTERVAL:
            return f"Error: minutes must be between {AGENT_MIN_INTERVAL} and {MAX_INTERVAL}."
        if not task.strip():
            return "Error: say what to do on each run."
        w = heartbeat.watch(minutes, task)
        return (
            f"Watch [{w['id']}] set: every {minutes} min, first run at {w['at']:%H:%M}, "
            "until you call stop_watch. Each run gets the task and what the last run did."
        )

    @_tool
    def stop_watch(id: str) -> str:
        print(f"[heartbeat] stop_watch: {id}")
        try:
            w = heartbeat.stop_watch(id)
        except ValueError as e:
            return f"Error: {e}"
        return f"Watch [{w['id']}] stopped: {w['reason']}"

    @_tool
    def wake_me_in(minutes: int, reason: str) -> str:
        print(f"[heartbeat] wake_me_in: {minutes} min ({reason!r})")
        if not 1 <= minutes <= MAX_INTERVAL:
            return f"Error: minutes must be between 1 and {MAX_INTERVAL}."
        at = heartbeat.wake_in(minutes, reason)
        return (
            f"You'll get a beat at {at:%H:%M}, with your "
            "reason read back to you. Your regular interval is unchanged."
        )

    return {"set_heartbeat": set_heartbeat, "wake_me_in": wake_me_in,
            "watch_every": watch_every, "stop_watch": stop_watch}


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
                "yourself, this sends the user the request instead. Not for "
                "watching one thing every few minutes: use watch_every."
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
    {
        "type": "function",
        "function": {
            "name": "watch_every",
            "description": (
                "Keep doing something every N minutes until stopped: watch a "
                "terminal or tmux session, keep steering a Claude Code session "
                "through a job, check a build or a reply. Use it whenever the "
                "user says 'every N minutes', 'keep an eye on', 'until I say "
                "stop' or 'liaise with'. Each run is a full heartbeat (quiet "
                "hours included) given the task and what the previous run did. "
                "It stands until stop_watch, so don't book it again."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "minutes": {
                        "type": "integer",
                        "description": f"Minutes between runs, {AGENT_MIN_INTERVAL} to {MAX_INTERVAL}.",
                    },
                    "task": {
                        "type": "string",
                        "description": (
                            "What to do each run, self-contained: which session or "
                            "file, the goal, and how to report (e.g. 'Read tmux "
                            "session cc; if Claude is waiting, answer or steer it "
                            "towards a production-ready build; ntfy the user only "
                            "on real progress or a question for them')."
                        ),
                    },
                },
                "required": ["minutes", "task"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stop_watch",
            "description": (
                "Stop a standing watch, when the user says stop or the job is "
                "done. Ids are in the watch list in your instructions."
            ),
            "parameters": {
                "type": "object",
                "properties": {"id": {"type": "string", "description": "The watch's id."}},
                "required": ["id"],
            },
        },
    },
]
