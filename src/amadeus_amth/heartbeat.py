"""The heartbeat: what Amadeus does while nobody is talking to it.

One loop in the background, three jobs:

  * beats      every `interval` minutes the full agent gets the housekeeping
               prompt plus a line of context (the time, how long the user
               has been quiet) and decides for itself whether anything is worth
               doing, or worth messaging the user about (outreach.py).
  * routines   the morning brief and the Sunday weekly digest, at fixed
               times in the user's timezone. Each follows a playbook in
               workspace/skills, and its reply is sent to them as a message.
  * sleep-time memory consolidation (memory/sleep_time.py), on a beat once
               the user has gone quiet and there is conversation it hasn't seen.

The pace is adjustable: from the settings panel, and by the agent itself
through set_heartbeat / wake_me_in (tools/heartbeat_tool.py). When the panel
has taken that permission away, the agent's change becomes a request the
user can apply or dismiss. Interval, permission, pending request and the
routines' last runs are saved to workspace/state/heartbeat.json, so a
restart neither forgets them nor sends this morning's brief twice.
"""

import asyncio
import calendar
import contextlib
import json
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import chat_log, outreach
from .memory import sleep_time
from .tools.workspace_tool import WORKSPACE_ROOT

# The user's timezone, e.g. "Europe/London", for when the server's clock runs
# on another one (UTC, typically). Unset means the server's local time.
try:
    TIMEZONE = ZoneInfo(os.environ["AMADEUS_TIMEZONE"]) if os.getenv("AMADEUS_TIMEZONE") else None
except ZoneInfoNotFoundError:
    print("[heartbeat] Unknown AMADEUS_TIMEZONE; using the server's local time.")
    TIMEZONE = None

STATE_PATH = WORKSPACE_ROOT / "state" / "heartbeat.json"

DEFAULT_INTERVAL = int(os.getenv("HEARTBEAT_MINUTES") or 60)
# Bounds for the settings panel.
MIN_INTERVAL, MAX_INTERVAL = 1, 1440
# The agent may pace itself, but not into a beat every minute.
AGENT_MIN_INTERVAL = 5

# Consolidation waits until the user has been quiet this long, so it never
# rewrites memory in the middle of a conversation.
CONSOLIDATE_AFTER_IDLE = timedelta(minutes=int(os.getenv("CONSOLIDATE_AFTER_IDLE_MINUTES") or 20))

# A routine missed while the server was down still runs if it comes back
# within this window; later than that, a morning brief is no use.
ROUTINE_GRACE = timedelta(hours=3)

ROUTINE_PROMPT = (
    "Routine: {label}. This is not a message from the user. Read "
    "skills/{skill}/SKILL.md and follow it. Your final reply is sent to them "
    "as a message from you, so write it to them, as short as the playbook "
    "allows."
)


def local_now() -> datetime:
    """The user's wall-clock time (see TIMEZONE). Routines run on it."""
    return datetime.now(TIMEZONE)


def ago(moment: datetime | None) -> str:
    """'25 min ago', '3 h 10 min ago', or 'not today' for None."""
    if moment is None:
        return "not today"
    minutes = int((datetime.now() - moment).total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} min ago"
    return f"{minutes // 60} h {minutes % 60} min ago"


@dataclass(frozen=True)
class Routine:
    name: str             # key in the state file
    label: str
    time: str             # "HH:MM", the user's local time
    weekday: int | None   # 0 = Monday … 6 = Sunday; None = every day
    skill: str            # the playbook it follows, skills/<skill>/SKILL.md

    def next_run(self, now: datetime, last_run: str | None) -> datetime:
        """When this routine is next due: today's slot if it hasn't run today
        and is still inside the grace window, otherwise the next matching day.
        A slot at or before `now` means it is due."""
        hour, minute = map(int, self.time.split(":"))
        for days_ahead in range(8):
            slot = (now + timedelta(days=days_ahead)).replace(
                hour=hour, minute=minute, second=0, microsecond=0
            )
            if self.weekday is not None and slot.weekday() != self.weekday:
                continue
            if slot.date().isoformat() == last_run or slot + ROUTINE_GRACE < now:
                continue
            return slot
        raise AssertionError("a weekly routine always has a slot within 8 days")


ROUTINES = (
    Routine("morning_brief", "Morning brief", os.getenv("MORNING_BRIEF_TIME") or "07:30", None, "morning-brief"),
    Routine("weekly_digest", "Weekly digest", os.getenv("WEEKLY_DIGEST_TIME") or "18:00", 6, "weekly-digest"),
)


class Heartbeat:
    def __init__(self):
        state = self._load()
        self.interval = state.get("interval_minutes", DEFAULT_INTERVAL)
        self.agent_can_adjust = state.get("agent_can_adjust", True)
        # name -> local date of the last run, "YYYY-MM-DD"
        self.routine_runs = state.get("routine_runs", {})
        # The agent's ask, when it may not change the pace itself:
        # {"minutes", "reason", "at"} until the user applies or dismisses it.
        self.request = state.get("request")
        # Who last changed the pace, to what and why: {"by", "minutes", "reason", "at"}.
        self.last_change = state.get("last_change")
        # How far through today's log consolidation has read, and what it did.
        self.consolidated = state.get("consolidated", {})

        self.next_beat_at = local_now() + timedelta(minutes=self.interval)
        self.wake_reason = None   # set by wake_me_in, read out on that beat
        self.last_beat = None     # {"at", "reply"}
        self._loop = None
        self._changed = asyncio.Event()

    # ---- state ----

    @staticmethod
    def _load() -> dict:
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _save(self):
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        state = {
            "interval_minutes": self.interval,
            "agent_can_adjust": self.agent_can_adjust,
            "routine_runs": self.routine_runs,
            "request": self.request,
            "last_change": self.last_change,
            "consolidated": self.consolidated,
        }
        STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")

    def _changed_now(self):
        """Save, wake the loop so it re-plans its sleep, and tell open web
        clients to refresh. Tools call in from worker threads, hence
        call_soon_threadsafe."""
        self._save()
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._changed.set)
        outreach.broadcast({"type": "settings"})

    # ---- changing the pace ----

    def set_interval(self, minutes: int, by: str = "user", reason: str = ""):
        """Beat every `minutes` from now on; the next beat is `minutes` away."""
        self.interval = minutes
        self.next_beat_at = local_now() + timedelta(minutes=minutes)
        self.last_change = {
            "by": by, "minutes": minutes, "reason": reason,
            "at": local_now().isoformat(timespec="minutes"),
        }
        if by == "user":
            self.request = None  # their own change settles any open ask
        self._changed_now()

    def set_agent_can_adjust(self, allowed: bool):
        self.agent_can_adjust = allowed
        self._changed_now()

    def request_interval(self, minutes: int, reason: str) -> str:
        """The agent's change, put to the user instead of applied."""
        self.request = {"minutes": minutes, "reason": reason, "at": local_now().isoformat(timespec="minutes")}
        self._changed_now()
        return outreach.post(
            f"Could I change my heartbeat from every {self.interval} to every "
            f"{minutes} minutes? {reason}\n\nYou can apply it in Settings → Heartbeat."
        )

    def answer_request(self, apply: bool):
        request, self.request = self.request, None
        if apply and request:
            self.set_interval(request["minutes"], by="user", reason=f"Amadeus asked: {request['reason']}")
        else:
            self._changed_now()

    def wake_in(self, minutes: float, reason: str = ""):
        """One beat sooner than planned; the interval itself is unchanged."""
        self.next_beat_at = min(self.next_beat_at, local_now() + timedelta(minutes=minutes))
        self.wake_reason = reason or None
        self._changed_now()

    # ---- the loop ----

    def _routine_slots(self) -> list[tuple[Routine, datetime]]:
        now = local_now()
        return [(r, r.next_run(now, self.routine_runs.get(r.name))) for r in ROUTINES]

    async def _sleep_until_due(self):
        # Cleared before planning, so a change that lands while we plan
        # still wakes the wait below instead of being lost.
        self._changed.clear()
        wake_at = min([self.next_beat_at, *(slot for _, slot in self._routine_slots())])
        seconds = (wake_at - local_now()).total_seconds()
        if seconds > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), seconds)

    async def run(self, agent):
        self._loop = asyncio.get_running_loop()
        while True:
            try:
                await self._sleep_until_due()
                for routine, slot in self._routine_slots():
                    if slot <= local_now():
                        await self.run_routine(agent, routine)
                if local_now() >= self.next_beat_at:
                    await self.beat(agent)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"Heartbeat error: {e!r}")
                # A persistent fault retries once a minute, not in a tight loop.
                await asyncio.sleep(60)

    def _beat_prompt(self, agent) -> str:
        now = local_now()
        lines = [
            f"[Heartbeat · {now:%a %d %b, %H:%M} · every {self.interval} min]",
            f"The user last messaged: {ago(chat_log.last_user_time())}.",
            f"You last reached out to them: {ago(outreach.last_posted_at)}.",
            f"Chat open on one of their devices right now: {'yes' if outreach.listening() else 'no'}.",
        ]
        if self.wake_reason:
            lines.append(f"You asked to be woken for this: {self.wake_reason}")
        return "\n".join(lines) + "\n\n" + agent.housekeeping_prompt

    async def beat(self, agent):
        # Rescheduled first, so a beat that fails can't fire again at once.
        # A set_heartbeat call during the beat reschedules on top of this.
        self.next_beat_at = local_now() + timedelta(minutes=self.interval)
        print("Heartbeat: beat")
        await self._maybe_consolidate(agent)

        prompt = self._beat_prompt(agent)
        self.wake_reason = None
        # Always the full agent, whatever the panel's chat mode: a beat needs
        # memory, messaging and its own pacing tools.
        reply = await agent.chat(prompt, speak=False, mode="full")
        # Beats never pass through /chat, so they are logged here, marked so
        # the chat UI never shows them as a reply.
        chat_log.append_log("Amadeus", f"{chat_log.HOUSEKEEPING_MARK} {reply}")
        self.last_beat = {"at": local_now().isoformat(timespec="minutes"), "reply": reply}
        outreach.broadcast({"type": "heartbeat"})

    async def run_routine(self, agent, routine: Routine):
        # Marked before it runs: a routine that fails is reported, not retried
        # every minute for the rest of its grace window.
        self.routine_runs[routine.name] = local_now().date().isoformat()
        self._save()
        print(f"Heartbeat: {routine.label}")
        prompt = ROUTINE_PROMPT.format(label=routine.label, skill=routine.skill)
        reply = await agent.chat(prompt, speak=False, mode="full")
        await asyncio.to_thread(outreach.post, reply, push=True)

    async def _maybe_consolidate(self, agent):
        last_user = chat_log.last_user_time()
        if last_user and datetime.now() - last_user < CONSOLIDATE_AFTER_IDLE:
            return  # mid-conversation

        today = date.today().isoformat()
        turns = chat_log.read_log()
        seen = self.consolidated.get("turns", 0) if self.consolidated.get("date") == today else 0
        unseen = turns[seen:]
        if not any(t["role"] == "user" for t in unseen):
            return

        summary = await sleep_time.consolidate(agent, unseen)
        self.consolidated = {
            "date": today, "turns": len(turns), "summary": summary,
            "at": local_now().isoformat(timespec="minutes"),
        }
        self._save()

    # ---- for the settings panel and dashboard ----

    def snapshot(self) -> dict:
        return {
            "interval_minutes": self.interval,
            "min_interval": MIN_INTERVAL,
            "max_interval": MAX_INTERVAL,
            "agent_min_interval": AGENT_MIN_INTERVAL,
            "agent_can_adjust": self.agent_can_adjust,
            "next_beat_at": self.next_beat_at.isoformat(timespec="seconds"),
            "wake_reason": self.wake_reason,
            "request": self.request,
            "last_change": self.last_change,
            "last_beat": self.last_beat,
            "consolidated": self.consolidated,
            "routines": [
                {
                    "name": routine.name,
                    "label": routine.label,
                    "schedule": (
                        f"{'Daily' if routine.weekday is None else calendar.day_name[routine.weekday] + 's'} "
                        f"{routine.time}"
                    ),
                    "last_run": self.routine_runs.get(routine.name),
                    "next_run": slot.isoformat(timespec="minutes"),
                }
                for routine, slot in self._routine_slots()
            ],
        }
