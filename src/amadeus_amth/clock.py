"""The user's wall clock, in one place.

Everything that stamps, schedules or compares a time goes through local_now():
the chat log, the message timestamps the model sees, the heartbeat and its
routines, quiet hours and follow-ups. Mixing the server's clock (often UTC in a
container) with the user's timezone meant a chat log that rolled over at the
wrong midnight and "last messaged 60 min ago" readings that were an hour out.

With AMADEUS_TIMEZONE set, local_now() is timezone-aware; without it, it is the
server's naive local time. Either way every time in the process is the same
kind, so they compare cleanly.
"""

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

load_dotenv()

# The user's timezone, e.g. "Europe/London". Unset means the server's local time.
try:
    TIMEZONE = ZoneInfo(os.environ["AMADEUS_TIMEZONE"]) if os.getenv("AMADEUS_TIMEZONE") else None
except ZoneInfoNotFoundError:
    print("[clock] Unknown AMADEUS_TIMEZONE; using the server's local time.")
    TIMEZONE = None

# "23-7": from 23:00 until 07:00 in the user's time. Set QUIET_HOURS= (blank)
# to switch quiet hours off.
QUIET_HOURS = os.getenv("QUIET_HOURS", "23-7").strip()


def local_now() -> datetime:
    """The user's wall-clock time."""
    return datetime.now(TIMEZONE)


def coerce(moment: datetime) -> datetime:
    """`moment` as the same kind of datetime local_now() returns, so a time
    saved under one AMADEUS_TIMEZONE setting still compares under another."""
    if TIMEZONE is None:
        return moment.astimezone().replace(tzinfo=None) if moment.tzinfo else moment
    return moment.replace(tzinfo=TIMEZONE) if moment.tzinfo is None else moment.astimezone(TIMEZONE)


def _quiet_span(spec: str = QUIET_HOURS) -> tuple[int, int] | None:
    if not spec:
        return None
    try:
        start, end = (int(h) % 24 for h in spec.split("-"))
    except ValueError:
        print(f"[clock] QUIET_HOURS={spec!r} is not like '23-7'; quiet hours are off.")
        return None
    return start, end


def quiet_now(now: datetime | None = None, spec: str = QUIET_HOURS) -> bool:
    """True inside quiet hours."""
    span = _quiet_span(spec)
    if span is None:
        return False
    start, end = span
    hour = (now or local_now()).hour
    if start > end:  # runs past midnight
        return hour >= start or hour < end
    return start <= hour < end


def quiet_ends_at(now: datetime | None = None, spec: str = QUIET_HOURS) -> datetime:
    """When the current quiet hours end (now, if they aren't on)."""
    now = now or local_now()
    span = _quiet_span(spec)
    if span is None or not quiet_now(now, spec):
        return now
    end = now.replace(hour=span[1], minute=0, second=0, microsecond=0)
    return end if end > now else end + timedelta(days=1)


def quiet_label(spec: str = QUIET_HOURS) -> str:
    span = _quiet_span(spec)
    return f"{span[0]:02d}:00 to {span[1]:02d}:00" if span else "off"


def ago(moment: datetime | None) -> str:
    """'25 min ago', '3 h 10 min ago', or 'not today' for None."""
    if moment is None:
        return "not today"
    minutes = max(0, int((local_now() - coerce(moment)).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min ago"
    return f"{minutes // 60} h {minutes % 60} min ago"


def stamp(moment: datetime | None = None) -> str:
    """How a moment is written for the model: 'Sun 2026-11-29 16:05'."""
    return f"{(moment or local_now()):%a %Y-%m-%d %H:%M}"
