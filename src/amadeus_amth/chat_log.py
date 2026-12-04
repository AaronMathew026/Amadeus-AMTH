"""The daily chat log — one plain-text file per day under workspace/chat_logs.

The web UI rebuilds a day's conversation from it (GET /history), the heartbeat
reads it to see how long the user has been quiet and what it last sent,
sleep-time consolidation reads it for what was said since the last pass, and
the agent's short-term memory is re-seeded from it at startup. It lives in its
own module so all of them can use it without importing app.py.

Days and times are the user's (clock.local_now), not the server's.
"""

import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path

from .clock import coerce, local_now
from .tools.workspace_tool import WORKSPACE_ROOT

CHAT_LOG_DIR = WORKSPACE_ROOT / "chat_logs"

# Heartbeat sweeps stay in the log file but never reach the chat UI.
HOUSEKEEPING_MARK = "(housekeeping beat)"
# A message Amadeus sent without being asked (see outreach.py). The mark stays
# in the file so history can show the message as such, and is stripped before
# the text reaches the UI.
PROACTIVE_MARK = "(reached out)"
# What the agent wrote mid-exchange before going back to its tools ("let me
# check that"). Shown in the chat UI as a small message so the user can follow
# along; kept out of the agent's memory, and out of everything here that reads
# the log as conversation (consolidation, the dashboard's counts).
INTERIM_MARK = "(interim)"
# The last line of a reply that asked the user to pick (ask_user): the
# options, so the buttons come back after a reload.
OPTIONS_MARK = "(options)"
OPTIONS_SEP = " | "
# A line under a reply that opened the viewer (show_files): the shows' ids,
# so its card comes back after a reload (viewer.py keeps the files).
SHOWN_MARK = "(shown)"

# Each turn starts with "[HH:MM] User: " or "[HH:MM] Amadeus: "; any line that
# doesn't is a continuation of a multi-line message.
TURN_HEADER = re.compile(r"^\[(\d{2}:\d{2})\] (User|Amadeus): ?(.*)$")
DAY_NAME = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Appends come from the event loop and from tool threads (outreach.post).
_lock = threading.Lock()


def log_path(day: date | str | None = None) -> Path:
    """The file for `day` (default today), without creating it."""
    if day is None:
        day = local_now().date()
    name = day if isinstance(day, str) else day.isoformat()
    if not DAY_NAME.match(name):
        raise ValueError(f"'{name}' is not a day like 2026-11-29.")
    return CHAT_LOG_DIR / f"{name}.txt"


def today_log() -> Path:
    """Path to today's chat log, created if it doesn't exist yet. Resolved on
    every call so a server left running past midnight rolls over to a new file."""
    CHAT_LOG_DIR.mkdir(parents=True, exist_ok=True)
    path = log_path()
    path.touch(exist_ok=True)
    return path


def append_log(speaker: str, text: str, options: list[str] | None = None,
               shown: list[str] | None = None):
    if shown:
        text = f"{text}\n{SHOWN_MARK} {' '.join(shown)}"
    if options:
        text = f"{text}\n{OPTIONS_MARK} {OPTIONS_SEP.join(options)}"
    with _lock, open(today_log(), "a", encoding="utf-8") as f:
        f.write(f"[{local_now():%H:%M}] {speaker}: {text}\n")


def _parse(lines: list[str]) -> list[dict]:
    turns = []
    for line in lines:
        header = TURN_HEADER.match(line)
        if header:
            time, speaker, text = header.groups()
            turns.append({"role": "user" if speaker == "User" else "bot", "time": time, "text": text})
        elif turns:
            turns[-1]["text"] += "\n" + line

    for turn in turns:
        for key, mark in (("proactive", PROACTIVE_MARK), ("interim", INTERIM_MARK)):
            turn[key] = turn["text"].startswith(mark)
            if turn[key]:
                turn["text"] = turn["text"][len(mark):].lstrip()
        head, sep, last = turn["text"].rpartition("\n")
        if sep and last.startswith(OPTIONS_MARK):
            turn["text"] = head
            turn["options"] = [o for o in last[len(OPTIONS_MARK):].strip().split(OPTIONS_SEP) if o]
        head, sep, last = turn["text"].rpartition("\n")
        if sep and last.startswith(SHOWN_MARK):
            turn["text"] = head
            turn["shown"] = last[len(SHOWN_MARK):].split()
    return turns


def read_log(
    include_housekeeping: bool = False,
    include_interim: bool = False,
    day: date | str | None = None,
) -> list[dict]:
    """A day's turns (default today) as {"role", "time", "text", "proactive",
    "interim", ["options"]} dicts, oldest first. Housekeeping beats and
    interim messages are left out unless asked for."""
    path = today_log() if day is None else log_path(day)
    try:
        with _lock:
            text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [
        t for t in _parse(text.splitlines())
        if (include_housekeeping or not t["text"].startswith(HOUSEKEEPING_MARK))
        and (include_interim or not t["interim"])
    ]


def last_user_time() -> datetime | None:
    """When the user last sent a message, today or yesterday; None if neither.

    Yesterday counts so that just after midnight a conversation still going
    doesn't read as "not today": the heartbeat would tell itself the user had
    gone quiet, and consolidation would start rewriting memory mid-chat."""
    now = local_now()
    for back in (0, 1):
        day = now.date() - timedelta(days=back)
        user_turns = [t for t in read_log(day=None if back == 0 else day) if t["role"] == "user"]
        if user_turns:
            hour, minute = map(int, user_turns[-1]["time"].split(":"))
            moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            return moment - timedelta(days=back)
    return None


def recent_proactive(limit: int = 5) -> list[dict]:
    """The last messages the agent sent unprompted, yesterday's included, so a
    beat just after midnight still knows what it said last night."""
    today = local_now().date()
    turns = []
    for day in (today - timedelta(days=1), today):
        turns += [{**t, "day": day.isoformat()} for t in read_log(day=day) if t["proactive"]]
    return turns[-limit:]


# Questions the user hasn't answered, for the heartbeat: old enough that a
# reply was due, recent enough to still matter, and only a few.
UNANSWERED_MIN_AGE = timedelta(minutes=30)
UNANSWERED_MAX_AGE = timedelta(hours=48)
UNANSWERED_LIMIT = 3


def unanswered(now: datetime | None = None) -> list[dict]:
    """Questions the agent put to the user that have had no reply: messages
    it sent first with a "?" in them, and replies that offered buttons, sent
    after the user's last message. Only those UNANSWERED_MIN_AGE to
    UNANSWERED_MAX_AGE old; the latest UNANSWERED_LIMIT, oldest first, each
    with its "day" and "at" (a datetime). An ordinary reply ending in a
    question ("anything else?") doesn't count."""
    now = now or local_now()
    turns = []
    for back in (2, 1, 0):
        day = now.date() - timedelta(days=back)
        turns += [{**t, "day": day.isoformat()} for t in read_log(day=day)]
    last_user = max((i for i, t in enumerate(turns) if t["role"] == "user"), default=-1)
    found = []
    for turn in turns[last_user + 1:]:
        if not ((turn["proactive"] and "?" in turn["text"]) or turn.get("options")):
            continue
        at = coerce(datetime.fromisoformat(f"{turn['day']}T{turn['time']}"))
        if UNANSWERED_MIN_AGE <= now - at <= UNANSWERED_MAX_AGE:
            found.append({**turn, "at": at})
    return found[-UNANSWERED_LIMIT:]


def list_days() -> list[str]:
    """Every day with a log, newest first."""
    if not CHAT_LOG_DIR.is_dir():
        return []
    days = [p.stem for p in CHAT_LOG_DIR.glob("*.txt") if DAY_NAME.match(p.stem) and p.stat().st_size]
    return sorted(days, reverse=True)


def search(query: str, limit: int = 50) -> list[dict]:
    """Turns containing `query` (case-insensitive), newest day first."""
    needle = query.strip().lower()
    if not needle:
        return []
    hits = []
    for day in list_days():
        for turn in reversed(read_log(day=day)):
            text = turn["text"]
            at = text.lower().find(needle)
            if at < 0:
                continue
            start = max(0, at - 60)
            snippet = ("…" if start else "") + text[start:at + len(needle) + 100].replace("\n", " ")
            hits.append({"day": day, "time": turn["time"], "role": turn["role"], "snippet": snippet})
            if len(hits) >= limit:
                return hits
    return hits


def drop_last_reply() -> bool:
    """Remove today's last reply from the log, for a regenerated answer. Only a
    reply (not a proactive message or an interim note), and only one that
    comes after the user's last message; interim notes and tool chatter
    between that message and the reply go with it. Housekeeping lines written
    meanwhile are kept."""
    path = today_log()
    with _lock:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        # Turn boundaries: (start line, end line, header match)
        spans = []
        for i, line in enumerate(lines):
            header = TURN_HEADER.match(line)
            if header:
                if spans:
                    spans[-1][1] = i
                spans.append([i, len(lines), header])
        last_user = max((n for n, s in enumerate(spans) if s[2][2] == "User"), default=None)
        if last_user is None:
            return False
        drop = []
        found = False
        for n in range(last_user + 1, len(spans)):
            text = spans[n][2][3]
            if text.startswith((HOUSEKEEPING_MARK, PROACTIVE_MARK)):
                continue
            drop.append(n)
            found = found or not text.startswith(INTERIM_MARK)
        if not found:
            return False
        keep = [
            line for i, line in enumerate(lines)
            if not any(spans[n][0] <= i < spans[n][1] for n in drop)
        ]
        path.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
    return True
