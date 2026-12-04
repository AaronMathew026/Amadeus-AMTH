"""Calendar tool: the user's Google Calendar, read-only, through the gog CLI.

Optional: it needs gog (gogcli) installed and authenticated on the server.
gog reads the account from GOG_ACCOUNT and its keyring password from
GOG_KEYRING_PASSWORD,
which load_dotenv puts into this process's environment, so the subprocess
inherits them. Every call carries --readonly: this tool can only look.

The output is gog's --plain format (stable TSV, one event per line), handed
to the model as it is. It reads that fine, and nothing here breaks if gog
renames a JSON field.

upcoming() is the heartbeat's look at the same calendar: today and tomorrow,
cached, with a short timeout, and None rather than an error when gog is
missing or fails, so a beat never waits on it or breaks because of it.
"""

import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from ._errors import tool_errors

# GOG_BIN for an unusual install; otherwise PATH, then uv/pipx's usual spot.
GOG = os.getenv("GOG_BIN") or shutil.which("gog") or str(Path.home() / ".local" / "bin" / "gog")

_TIMEOUT = 60
MAX_DAYS = 31

# The heartbeat's calendar line. BEAT_CALENDAR=0 leaves it out.
BEAT_CALENDAR = (os.getenv("BEAT_CALENDAR") or "1").strip().lower() not in ("0", "false", "no", "off")
UPCOMING_TIMEOUT = 10       # seconds; a beat doesn't wait a minute for it
UPCOMING_TTL = 30 * 60      # seconds a result (or a failure) is reused
UPCOMING_LINES = 10
UPCOMING_CHARS = 800


class CalendarError(Exception):
    """Reported to the model as an ordinary "Error: ..." string."""


_tool = tool_errors(
    own=(CalendarError,),
    special=(
        (FileNotFoundError, lambda name, e: f"Error: gog is not installed (looked for {GOG}); set GOG_BIN in .env."),
        (subprocess.TimeoutExpired, lambda name, e: f"Error: gog took longer than {_TIMEOUT}s and was stopped."),
    ),
)


@_tool
def calendar_events(start: str = "today", days: int = 1, calendar: str = "") -> str:
    """Events from `start` for `days` days, one per line."""
    print(f"[calendar] calendar_events: from {start!r} for {days} day(s)")
    if not 1 <= days <= MAX_DAYS:
        raise CalendarError(f"days must be between 1 and {MAX_DAYS}.")
    return _events(start, days, calendar, _TIMEOUT) or f"No events from {start} over {days} day(s)."


def _events(start: str, days: int, calendar: str, timeout: int) -> str:
    """gog's --plain listing, stripped; "" when there are no events."""
    command = [
        GOG, "--readonly", "--no-input", "calendar", "events",
        "--from", start, "--days", str(days), "--max", "250", "--plain",
    ]
    if calendar:
        command += ["--cal", calendar]
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        # An expired token shows up here as invalid_grant: the fix is a
        # `gog auth` re-login by the user, never a retry loop.
        raise CalendarError(f"gog exited {result.returncode}: {result.stderr.strip()[:500]}")
    return result.stdout.strip()


_upcoming_lock = threading.Lock()
_upcoming: tuple[float, str | None] | None = None   # (monotonic time, result)


def upcoming() -> str | None:
    """Today's and tomorrow's events as gog lists them, at most
    UPCOMING_LINES lines and UPCOMING_CHARS characters, for a heartbeat's
    context. None when switched off, gog isn't installed, or the call failed;
    "" when the calendar is empty. A result, failures included, is reused for
    UPCOMING_TTL, so close beats share one call and a broken gog is tried
    twice an hour rather than on every beat."""
    global _upcoming
    if not BEAT_CALENDAR or not Path(GOG).is_file():
        return None
    with _upcoming_lock:
        if _upcoming is not None and time.monotonic() - _upcoming[0] < UPCOMING_TTL:
            return _upcoming[1]
        try:
            lines = _events("today", 2, "", UPCOMING_TIMEOUT).splitlines()
        except (CalendarError, OSError, subprocess.TimeoutExpired) as e:
            print(f"[calendar] Heartbeat calendar unavailable, retrying in {UPCOMING_TTL // 60} min: {e}")
            result = None
        else:
            result = "\n".join(lines[:UPCOMING_LINES])[:UPCOMING_CHARS]
            if len(lines) > UPCOMING_LINES:
                result += f"\n(+{len(lines) - UPCOMING_LINES} more)"
        _upcoming = (time.monotonic(), result)
        return result


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "calendar_events",
            "description": (
                "Lists the user's Google Calendar events over a window of days "
                "(read-only), one event per line with start, end and title. "
                "Times are in their calendar's timezone."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start": {
                        "type": "string",
                        "description": (
                            "Where the window starts: 'today', 'tomorrow', a weekday "
                            "such as 'monday', or a date like 2026-12-01. Defaults to today."
                        ),
                    },
                    "days": {
                        "type": "integer",
                        "description": f"How many days the window covers, 1 to {MAX_DAYS}. Defaults to 1.",
                    },
                    "calendar": {
                        "type": "string",
                        "description": "A calendar's name or id. Omit for their primary calendar.",
                    },
                },
                "required": [],
            },
        },
    }
]

FUNCTIONS = {"calendar_events": calendar_events}
