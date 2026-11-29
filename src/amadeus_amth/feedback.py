"""Thumbs up / down on replies, from the web UI.

Each rating is one JSON line in workspace/state/feedback.jsonl: when, the
rating, the reply, the message it answered and an optional note. It is read by
two things:

  * you, to see where replies go wrong (and to grow the eval set in evals/);
  * sleep-time consolidation, which folds lasting lessons ("keeps sending
    bullet lists for small talk") into core memory, so the next conversation
    already knows.
"""

import json
import threading

from .clock import local_now
from .tools.workspace_tool import WORKSPACE_ROOT

PATH = WORKSPACE_ROOT / "state" / "feedback.jsonl"
# What one entry keeps of the reply and the message; enough to recognise them.
TEXT_CHARS = 2000

_lock = threading.Lock()


def record(rating: str, reply: str, prompt: str = "", note: str = "") -> dict:
    entry = {
        "at": local_now().isoformat(timespec="minutes"),
        "rating": rating,
        "reply": reply.strip()[:TEXT_CHARS],
        "prompt": prompt.strip()[:TEXT_CHARS],
        "note": note.strip()[:500],
    }
    with _lock:
        PATH.parent.mkdir(parents=True, exist_ok=True)
        with PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def read_all() -> list[dict]:
    with _lock:
        try:
            lines = PATH.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return entries


def since(seen: int) -> tuple[list[dict], int]:
    """Entries after the first `seen`, and the new total to remember."""
    entries = read_all()
    return entries[seen:], len(entries)


def summary() -> dict:
    entries = read_all()
    return {
        "up": sum(e.get("rating") == "up" for e in entries),
        "down": sum(e.get("rating") == "down" for e in entries),
        "recent": entries[-10:][::-1],
    }


def for_prompt(entries: list[dict]) -> str:
    """Feedback as consolidation reads it."""
    lines = []
    for e in entries:
        verdict = "GOOD" if e.get("rating") == "up" else "BAD"
        note = f" — their note: {e['note']}" if e.get("note") else ""
        lines.append(
            f"[{verdict}{note}] They said: {e.get('prompt', '')[:300]!r} / "
            f"You replied: {e.get('reply', '')[:600]!r}"
        )
    return "\n".join(lines)
