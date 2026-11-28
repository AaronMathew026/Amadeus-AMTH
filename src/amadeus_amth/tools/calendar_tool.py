"""Calendar tool: the user's Google Calendar, read-only, through the gog CLI.

Optional: it needs gog (gogcli) installed and authenticated on the server.
gog reads the account from GOG_ACCOUNT and its keyring password from
GOG_KEYRING_PASSWORD,
which load_dotenv puts into this process's environment, so the subprocess
inherits them. Every call carries --readonly: this tool can only look.

The output is gog's --plain format (stable TSV, one event per line), handed
to the model as it is. It reads that fine, and nothing here breaks if gog
renames a JSON field.
"""

import functools
import os
import shutil
import subprocess
from pathlib import Path

# GOG_BIN for an unusual install; otherwise PATH, then uv/pipx's usual spot.
GOG = os.getenv("GOG_BIN") or shutil.which("gog") or str(Path.home() / ".local" / "bin" / "gog")

_TIMEOUT = 60
MAX_DAYS = 31


class CalendarError(Exception):
    """Reported to the model as an ordinary "Error: ..." string."""


def _tool(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except CalendarError as e:
            return f"Error: {e}"
        except FileNotFoundError:
            return f"Error: gog is not installed (looked for {GOG}); set GOG_BIN in .env."
        except subprocess.TimeoutExpired:
            return f"Error: gog took longer than {_TIMEOUT}s and was stopped."

    return wrapper


@_tool
def calendar_events(start: str = "today", days: int = 1, calendar: str = "") -> str:
    """Events from `start` for `days` days, one per line."""
    print(f"[calendar] calendar_events: from {start!r} for {days} day(s)")
    if not 1 <= days <= MAX_DAYS:
        raise CalendarError(f"days must be between 1 and {MAX_DAYS}.")
    command = [
        GOG, "--readonly", "--no-input", "calendar", "events",
        "--from", start, "--days", str(days), "--max", "250", "--plain",
    ]
    if calendar:
        command += ["--cal", calendar]
    result = subprocess.run(command, capture_output=True, text=True, timeout=_TIMEOUT)
    if result.returncode != 0:
        # An expired token shows up here as invalid_grant: the fix is a
        # `gog auth` re-login by the user, never a retry loop.
        raise CalendarError(f"gog exited {result.returncode}: {result.stderr.strip()[:500]}")
    return result.stdout.strip() or f"No events from {start} over {days} day(s)."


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
