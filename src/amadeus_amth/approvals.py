"""Approvals: risky terminal commands wait for the user's OK.

The terminal policy (tools/terminal_linux.py) refuses what can never be undone
and, at MEDIUM, what administers the machine. Between those sits a band of
commands that are often exactly right but expensive when wrong: a recursive
delete, a force-push, `git reset --hard`, killing processes by name. For those
the agent is no longer trusted to decide alone:

  1. the command is refused with an approval id, and the web UI shows the user
     an Approve / Deny card under the reply (agent.py emits the event);
  2. Approve marks that exact command as allowed once, for APPROVAL_TTL;
  3. the UI tells the agent it was approved, the agent runs the same command
     again, and this time check_command() consumes the approval and lets it by.

Approvals can only be asked for while the user is chatting. On a heartbeat
nobody is there to press the button, so the command is simply refused with a
note to bring it up later. `interactive` carries that across the worker
threads tools run in (asyncio.to_thread copies context variables).

Two ways past the cards, both chosen by the user:

  * "Approve all" on a card approves every open request at once and lets
    anything else risky through for APPROVAL_TTL, without asking again.
  * The "auto" approval mode (Settings) never asks: risky commands run
    straight away, on heartbeats too. It is saved, so it survives a restart.
    Commands the terminal policy refuses outright stay refused either way.
"""

import json
import secrets
import threading
import time
from contextvars import ContextVar
from datetime import datetime, timedelta

from .tools.workspace_tool import WORKSPACE_ROOT

# True while the current agent run is a live chat with the user.
interactive: ContextVar[bool] = ContextVar("approvals_interactive", default=False)

# How long an approval, and an unanswered request, stays valid.
APPROVAL_TTL = 15 * 60

_lock = threading.Lock()
_pending: dict[str, dict] = {}     # id -> {"id", "command", "reason", "at"}
_approved: dict[str, float] = {}   # command -> monotonic expiry
_allow_all_until = 0.0             # monotonic; "Approve all" lets everything by until then

MODES = ("ask", "auto")
STATE_PATH = WORKSPACE_ROOT / "state" / "approvals.json"


def _load_mode() -> str:
    try:
        mode = json.loads(STATE_PATH.read_text(encoding="utf-8")).get("mode")
    except (OSError, json.JSONDecodeError, AttributeError):
        return "ask"
    return mode if mode in MODES else "ask"


_mode = _load_mode()


def mode() -> str:
    return _mode


def set_mode(new_mode: str):
    """"ask" shows a card for each risky command; "auto" runs them unasked."""
    global _mode
    if new_mode not in MODES:
        raise ValueError(f"unknown approval mode {new_mode!r}")
    with _lock:
        _mode = new_mode
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps({"mode": new_mode}, indent=2), encoding="utf-8")


def _expire(now: float):
    for key, entry in list(_pending.items()):
        if now - entry["at"] > APPROVAL_TTL:
            del _pending[key]
    for command, until in list(_approved.items()):
        if until < now:
            del _approved[command]


def request(command: str, reason: str) -> str:
    """Ask for `command`; returns the request's id. Asking again for the same
    command reuses the open request instead of stacking cards."""
    command = command.strip()
    with _lock:
        now = time.monotonic()
        _expire(now)
        for entry in _pending.values():
            if entry["command"] == command:
                return entry["id"]
        request_id = secrets.token_hex(4)
        _pending[request_id] = {"id": request_id, "command": command, "reason": reason, "at": now}
        return request_id


def get(request_id: str) -> dict | None:
    with _lock:
        entry = _pending.get(request_id)
        return dict(entry) if entry else None


def decide(request_id: str, approve: bool) -> dict | None:
    """Answer a request. Returns it, or None if it has expired or never existed."""
    with _lock:
        now = time.monotonic()
        _expire(now)
        entry = _pending.pop(request_id, None)
        if entry is None:
            return None
        if approve:
            _approved[entry["command"]] = now + APPROVAL_TTL
        return {**entry, "approved": approve}


def approve_all() -> list[dict]:
    """Approve every open request, and let anything else risky through for
    APPROVAL_TTL without asking. Returns the requests it approved."""
    global _allow_all_until
    with _lock:
        now = time.monotonic()
        _expire(now)
        entries = list(_pending.values())
        _pending.clear()
        for entry in entries:
            _approved[entry["command"]] = now + APPROVAL_TTL
        _allow_all_until = now + APPROVAL_TTL
        return [{"id": e["id"], "command": e["command"], "reason": e["reason"]} for e in entries]


def stop_allow_all():
    """End an "Approve all" window early: back to asking."""
    global _allow_all_until
    with _lock:
        _allow_all_until = 0.0


def allow_all_until() -> str | None:
    """When the "Approve all" window ends, as a local ISO time, or None."""
    left = _allow_all_until - time.monotonic()
    if left <= 0:
        return None
    return (datetime.now().astimezone() + timedelta(seconds=left)).isoformat(timespec="seconds")


def waived() -> bool:
    """True when risky commands need no card: auto mode, or "Approve all"."""
    return _mode == "auto" or _allow_all_until > time.monotonic()


def consume(command: str) -> bool:
    """True, once, if the user approved exactly this command."""
    with _lock:
        now = time.monotonic()
        _expire(now)
        return _approved.pop(command.strip(), None) is not None


def pending() -> list[dict]:
    with _lock:
        _expire(time.monotonic())
        return [
            {"id": e["id"], "command": e["command"], "reason": e["reason"]}
            for e in _pending.values()
        ]
