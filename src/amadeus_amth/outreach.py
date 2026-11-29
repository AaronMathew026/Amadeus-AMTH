"""Messages Amadeus sends first: the message-first half of the agent.

Normally Amadeus only speaks when spoken to. post() lets it start the
conversation: a heartbeat that noticed something, a routine (the morning
brief, the Sunday digest), or the send_message tool hands it a message, and it

  * lands in today's chat log, so /history shows it after a reload,
  * goes live to every web client listening on GET /events, and
  * is pushed to the user's phone through ntfy when no client is listening
    (or always, for routines), so it is never sent into an empty room.

A heartbeat runs on a throwaway context (agent.chat(commit=False)), so the
messages it sent would otherwise never reach the agent's conversation memory
and a reply to "how did the interview go?" would arrive out of nowhere.
While `collecting` holds a list, every post is also appended to it; the
heartbeat sets one around each run and commits what was sent.

Tools run in worker threads, so everything here that touches the event loop
goes through call_soon_threadsafe. Context variables are copied into those
threads, and the list inside is shared, so a post from a tool lands in the
heartbeat's list.
"""

import asyncio
from contextvars import ContextVar
from datetime import datetime

from . import chat_log
from .clock import local_now
from .persona import persona_name
from .tools import ntfy_tool

# ntfy shows a notification, not a document: long messages are cut and the
# rest is waiting in the chat.
NTFY_CHARS = 600

_subscribers: set[asyncio.Queue] = set()
_loop: asyncio.AbstractEventLoop | None = None

# When Amadeus last reached out, so a heartbeat can tell how recently it did.
last_posted_at: datetime | None = None

# See the module docstring: [(time, text), ...] for the run collecting.
collecting: ContextVar[list | None] = ContextVar("outreach_collecting", default=None)


def subscribe() -> asyncio.Queue:
    """A queue that receives every event from now on. Called from GET /events,
    so always on the event loop."""
    global _loop
    _loop = asyncio.get_running_loop()
    queue = asyncio.Queue()
    _subscribers.add(queue)
    return queue


def unsubscribe(queue: asyncio.Queue):
    _subscribers.discard(queue)


def listening() -> bool:
    """True while at least one web client has the chat open."""
    return bool(_subscribers)


def broadcast(event: dict):
    """Hand `event` to every open /events stream. Safe from any thread."""
    if _loop is None:
        return
    for queue in list(_subscribers):
        _loop.call_soon_threadsafe(queue.put_nowait, event)


def post(text: str, push: bool = False, urgent: bool = False) -> str:
    """Send the user a message they didn't ask for; say how it was delivered.

    `push` sends it to their phone even while the chat is open (routines do,
    so the morning brief buzzes like an alarm would). `urgent` raises the
    ntfy priority.
    """
    global last_posted_at
    text = text.strip()
    if not text:
        return "Nothing sent: the message was empty."

    chat_log.append_log("Amadeus", f"{chat_log.PROACTIVE_MARK} {text}")
    last_posted_at = local_now()
    sink = collecting.get()
    if sink is not None:
        sink.append((last_posted_at, text))
    shown = listening()
    broadcast({"type": "message", "text": text, "time": f"{last_posted_at:%H:%M}"})

    delivered = ["shown live in the chat"] if shown else ["saved to the chat"]
    if push or not shown:
        body = text if len(text) <= NTFY_CHARS else text[:NTFY_CHARS] + "… (the rest is in the chat)"
        result = ntfy_tool.send_ntfy(
            body,
            title=persona_name(),
            priority="high" if urgent else "default",
            tags="speech_balloon",
        )
        delivered.append("pushed to their phone" if not result.startswith("Error") else f"phone push failed ({result})")
    return "Message " + " and ".join(delivered) + "."
