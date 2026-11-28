"""The daily chat log — one plain-text file per day under workspace/chat_logs.

The web UI rebuilds today's conversation from it (GET /history), the heartbeat
reads it to see how long the user has been quiet, and sleep-time consolidation
reads it for what was said since the last pass. It lives in its own module so
all three can use it without importing app.py.
"""

import re
from datetime import datetime
from pathlib import Path

from .tools.workspace_tool import WORKSPACE_ROOT

CHAT_LOG_DIR = WORKSPACE_ROOT / "chat_logs"

# Heartbeat sweeps stay in the log file but never reach the chat UI.
HOUSEKEEPING_MARK = "(housekeeping beat)"
# A message Amadeus sent without being asked (see outreach.py). The mark stays
# in the file so history can show the message as such, and is stripped before
# the text reaches the UI.
PROACTIVE_MARK = "(reached out)"

# Each turn starts with "[HH:MM] User: " or "[HH:MM] Amadeus: "; any line that
# doesn't is a continuation of a multi-line message.
TURN_HEADER = re.compile(r"^\[(\d{2}:\d{2})\] (User|Amadeus): ?(.*)$")


def today_log() -> Path:
    """Path to today's chat log, created if it doesn't exist yet. Resolved on
    every call so a server left running past midnight rolls over to a new file."""
    CHAT_LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = CHAT_LOG_DIR / f"{datetime.now():%Y-%m-%d}.txt"
    path.touch(exist_ok=True)
    return path


def append_log(speaker: str, text: str):
    with open(today_log(), "a", encoding="utf-8") as f:
        f.write(f"[{datetime.now():%H:%M}] {speaker}: {text}\n")


def read_log(include_housekeeping: bool = False) -> list[dict]:
    """Today's turns as {"role", "time", "text", "proactive"} dicts, oldest
    first. Housekeeping beats are left out unless asked for."""
    turns = []
    with open(today_log(), "r", encoding="utf-8", errors="replace") as f:
        for line in f.read().splitlines():
            header = TURN_HEADER.match(line)
            if header:
                time, speaker, text = header.groups()
                turns.append({"role": "user" if speaker == "User" else "bot", "time": time, "text": text})
            elif turns:
                turns[-1]["text"] += "\n" + line

    for turn in turns:
        turn["proactive"] = turn["text"].startswith(PROACTIVE_MARK)
        if turn["proactive"]:
            turn["text"] = turn["text"][len(PROACTIVE_MARK):].lstrip()
    if include_housekeeping:
        return turns
    return [t for t in turns if not t["text"].startswith(HOUSEKEEPING_MARK)]


def last_user_time() -> datetime | None:
    """When the user last sent a message today, or None if they haven't yet."""
    user_turns = [t for t in read_log() if t["role"] == "user"]
    if not user_turns:
        return None
    hour, minute = map(int, user_turns[-1]["time"].split(":"))
    return datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
