"""The heartbeat: what Amadeus does while nobody is talking to it.

One loop in the background, four jobs:

  * beats      every `interval` minutes the agent may wake, look around and
               decide whether anything is worth doing or messaging the user
               about (outreach.py). Most beats have nothing to do, so a beat
               first asks one cheap, tool-free question ("is there anything
               here worth a full run?") and only then runs the full agent.
               In quiet hours a beat is skipped unless the agent booked it.
  * scheduled  tasks the agent booked for itself with schedule (followups.py):
               a one-off at a time, or a job repeating every N minutes until
               cancelled ("read the Claude Code session in tmux every 5
               minutes and keep it moving"). The loop wakes when one falls
               due and runs a full beat for it, quiet hours and triage
               notwithstanding; a repeating one is handed what its last run
               did.
  * routines   the morning brief and the Sunday weekly digest, at fixed
               times in the user's timezone. Each follows a playbook in
               workspace/skills, and its reply is sent to them as a message.
  * sleep-time memory consolidation (memory/sleep_time.py), on a beat once
               the user has gone quiet and there is conversation (or reply
               feedback) it hasn't seen.

Beats and routines run on a throwaway copy of the conversation
(agent.chat(commit=False)): their prompts, tool calls and log lines used to be
committed into the same short-term memory as the user's conversation, an
hour's worth at a time, pushing the real conversation out. Only what they
actually sent the user is kept (agent.remember_sent).

The pace is adjustable: from the settings panel, and by the agent itself
through set_heartbeat (tools/heartbeat_tool.py). When the panel
has taken that permission away, the agent's change becomes a request the
user can apply or dismiss. Interval, permission, pending request and the
routines' last runs are saved to workspace/state/heartbeat.json, so a
restart neither forgets them nor sends this morning's brief twice.
"""

import asyncio
import calendar
import contextlib
import contextvars
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from . import chat_log, feedback, followups, outreach
from .clock import ago, coerce, local_now, quiet_label, quiet_now
from .memory import core_memory, review as memory_review, sleep_time
from .promises import PROMISE
from .state import load_json, save_json
from .structured import parse_json
from .tools import calendar_tool
from .tools.workspace_tool import WORKSPACE_ROOT

STATE_PATH = WORKSPACE_ROOT / "state" / "heartbeat.json"

DEFAULT_INTERVAL = int(os.getenv("HEARTBEAT_MINUTES") or 60)
# Bounds for the settings panel.
MIN_INTERVAL, MAX_INTERVAL = 1, 1440
# The agent may pace itself, but not into a beat every minute.
AGENT_MIN_INTERVAL = 5

# Consolidation waits until the user has been quiet this long, so it never
# rewrites memory in the middle of a conversation.
CONSOLIDATE_AFTER_IDLE = timedelta(minutes=int(os.getenv("CONSOLIDATE_AFTER_IDLE_MINUTES") or 20))
# The weekly dry-run review of long-term memory (memory/review.py), on a quiet
# beat like consolidation. MEMORY_REVIEW=0 turns it off.
MEMORY_REVIEW = (os.getenv("MEMORY_REVIEW") or "1").strip().lower() not in ("0", "false", "no", "off")
MEMORY_REVIEW_EVERY = timedelta(days=7)
# After days without a pass (the server was down, or no beat found the user
# idle), consolidation reads each of them, back this many days at most.
CONSOLIDATE_LOOKBACK_DAYS = 7

# A routine missed while the server was down still runs if it comes back
# within this window; later than that, a morning brief is no use.
ROUTINE_GRACE = timedelta(hours=3)

# The pre-check before a full beat. BEAT_TRIAGE=0 runs every beat in full.
TRIAGE = (os.getenv("BEAT_TRIAGE") or "1").strip().lower() not in ("0", "false", "no", "off")
# However quiet things look, a full beat runs at least this often, so
# housekeeping still happens.
TRIAGE_STALE = timedelta(hours=3)
# How much of a beat's log line is handed to the next beat.
NOTE_CHARS = 600
# How long to wait before retrying a due task after the model was unreachable.
FOLLOWUP_RETRY = timedelta(minutes=5)

ROUTINE_PROMPT = (
    "Routine: {label}. This is not a message from the user. Read "
    "skills/{skill}/SKILL.md and follow it. Your final reply is sent to them "
    "as a message from you, so write it to them in your own voice from "
    "SOUL.md, with its priorities (their wellbeing, then university, then "
    "everything else), as short as the playbook allows. If your recent "
    "messages above show you have already sent them today's {label_lower} "
    "(or the same thing under another name), reply with exactly "
    f"{{skip}} and nothing will be sent."
)
# A routine's reply that means "already done": nothing is sent.
ROUTINE_SKIP = "SKIP"

TRIAGE_PROMPT = (
    "You decide whether this heartbeat runs the assistant in full (with tools) "
    "or is skipped. The assistant is meant to be proactive: it works for the "
    "user between conversations, not only when spoken to. Run it whenever "
    "there is something it could move forward or check now:\n"
    "- open work with a next step it can take itself (a project, task or "
    "\"next\" in core memory: research, a draft, a plan, prep for something "
    "in the coming days, verifying something it or another agent built);\n"
    "- a job, terminal or coding session it started that may have moved on;\n"
    "- a standing order or promise (in core memory or the conversation) "
    "that no scheduled task covers;\n"
    "- a deadline or event within about a day, or news the user would want;\n"
    "- a question you asked them that has gone unanswered for hours and "
    "still matters;\n"
    "- the user's wellbeing (very late, very early, a hard day) suggesting a "
    "check-in.\n"
    "The user being active in the chat is not a reason to skip: background "
    "work doesn't need to message them. Skip only when nothing above applies, "
    "or the last heartbeat's note shows it already covered the same ground "
    "and nothing has changed since. If the last full run was more than "
    "{stale} hours ago, run anyway.\n"
    'Return JSON: {{"act": true or false, "reason": "a few words"}}.'
)

# Closes every beat's prompt, after the housekeeping prompt (which the panel
# or .env may replace): whatever that says about chores, a beat is for moving
# the user's work forward.
BEAT_DIRECTIVE = (
    "Use this beat to get something done for them:\n"
    "1. Pick the one or two most valuable things you can move forward right "
    "now and do them with your tools: the next step on an open loop in core "
    "memory, a check on a session or job you started, preparation for "
    "what's coming in the next few days (research, a draft, a plan, "
    "materials), or a fix for something you noticed. Save what you make in "
    "the workspace.\n"
    "2. Every standing order or promise in core memory or the conversation "
    "needs a scheduled task behind it: book any that are missing with "
    "schedule.\n"
    "3. Message them (send_message) only for something they'd want now: work "
    "you finished, something that matters, a deadline, their wellbeing.\n"
    "4. Reply with your log line: what you did, and the next step you'd take. "
    "It is handed to your next heartbeat."
)

# Set while a beat or routine runs. Their prompt already opens with what the
# last beat did (_context_lines), so the system prompt leaves it out rather
# than sending the same note twice. A context variable, not a flag on the
# Heartbeat: a user's chat running alongside a beat still gets it.
_unprompted = contextvars.ContextVar("unprompted", default=False)

# Sent once, at most, after a beat or routine whose messages to the user
# promise later action with nothing booked behind it. The chat loop does the
# same for replies (agent.PROMISE_NUDGE); a beat's messages are its replies.
PROMISE_CHECK = (
    "[Not from the user] Just now you told them: {quotes}. Nothing is booked "
    "behind it, and words alone are forgotten. Back it now with schedule (a "
    "time, in N minutes, or every N minutes). If it was not a real promise, "
    "call nothing. Then reply with just: ok"
)

TRIAGE_FORMAT = {
    "type": "object",
    "properties": {"act": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["act", "reason"],
}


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


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat(timespec="minutes") if moment else None


def _parse(text: str | None) -> datetime | None:
    try:
        return coerce(datetime.fromisoformat(text)) if text else None
    except ValueError:
        return None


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
        # How many feedback entries consolidation has already read.
        self.feedback_seen = state.get("feedback_seen", 0)
        # The last memory review that ran: {"at", "summary"}.
        self.memory_review = state.get("memory_review") or {}
        # When a beat last ran the full agent (not skipped by triage).
        self.last_full_beat = _parse(state.get("last_full_beat"))
        # What that beat did, its log line: beats run on a throwaway copy of
        # the conversation, so this is how the next beat knows.
        self.last_full_reply = state.get("last_full_reply") or ""

        self.next_beat_at = local_now() + timedelta(minutes=self.interval)
        # Extra beats booked by code (wake_in: an n8n event, the dashboard's
        # "run now"), [{"at", "reason"}], soonest first. Kept
        # apart from the regular pace: a booking used to be just an earlier
        # next_beat_at plus a reason, so the next hourly beat picked the reason
        # up early. A 05:45 booking made at 01:00 ran in full at 02:00, in
        # quiet hours, booked itself again, and so on every hour all night.
        # Saved, so a restart doesn't forget them.
        self.wakes = [
            {"at": at, "reason": str(w.get("reason") or "")}
            for w in state.get("wakes") or []
            if isinstance(w, dict) and (at := _parse(w.get("at")))
            # One that fell due hours ago, while the server was down, is no
            # use any more (a "05:45 pre-wake" at noon); same grace as routines.
            and at + ROUTINE_GRACE > local_now()
        ]
        self.wakes.sort(key=lambda w: w["at"])
        self.last_beat = None     # {"at", "reply", "skipped"}
        self._followup_retry_at = None
        self._loop = None
        self._changed = asyncio.Event()

    # ---- state ----

    @staticmethod
    def _load() -> dict:
        return load_json(STATE_PATH, {})

    def _save(self):
        state = {
            "interval_minutes": self.interval,
            "agent_can_adjust": self.agent_can_adjust,
            "routine_runs": self.routine_runs,
            "request": self.request,
            "last_change": self.last_change,
            "consolidated": self.consolidated,
            "feedback_seen": self.feedback_seen,
            "memory_review": self.memory_review,
            "last_full_beat": _iso(self.last_full_beat),
            "last_full_reply": self.last_full_reply,
            "wakes": [{"at": _iso(w["at"]), "reason": w["reason"]} for w in self.wakes],
        }
        save_json(STATE_PATH, state)

    def _changed_now(self):
        """Save, wake the loop so it re-plans its sleep, and tell open web
        clients to refresh. Tools call in from worker threads, hence
        call_soon_threadsafe."""
        self._save()
        self.poke()
        outreach.broadcast({"type": "settings"})

    def poke(self):
        """Make the loop re-plan its sleep (a new follow-up, a changed pace).
        Safe from any thread."""
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._changed.set)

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

    # Two bookings this close together are one: the newer reason replaces the
    # older (the latest instruction wins, and an n8n event batch that grows
    # doesn't stack up copies of itself).
    WAKE_MERGE = timedelta(minutes=1)

    def wake_in(self, minutes: float, reason: str = "") -> datetime:
        """Book one extra beat `minutes` from now; the regular pace is
        unchanged. A booked beat always runs in full, quiet hours included,
        and only once its time has come. Returns when it will run."""
        at = local_now() + timedelta(minutes=minutes)
        reason = reason or "booked beat"
        near = next((w for w in self.wakes if abs(w["at"] - at) <= self.WAKE_MERGE), None)
        if near is not None:
            near["at"], near["reason"] = min(near["at"], at), reason
        else:
            self.wakes.append({"at": at, "reason": reason})
        self.wakes.sort(key=lambda w: w["at"])
        self._changed_now()
        return min(at, near["at"]) if near else at

    @property
    def wake_reason(self) -> str | None:
        """The reason of the soonest booked beat, or None when none is booked."""
        return self.wakes[0]["reason"] if self.wakes else None

    def _take_due_wakes(self) -> str | None:
        """The reasons of every booking whose time has come, removed; None if none has."""
        now = local_now()
        due = [w for w in self.wakes if w["at"] <= now]
        if not due:
            return None
        self.wakes = [w for w in self.wakes if w["at"] > now]
        self._save()
        reasons = list(dict.fromkeys(w["reason"] for w in due))
        return reasons[0] if len(reasons) == 1 else "\n".join(f"- {r}" for r in reasons)

    def next_wake(self) -> datetime:
        """When the next beat of any kind runs: the regular one or a booking."""
        return min([self.next_beat_at, *(w["at"] for w in self.wakes[:1])])

    # ---- the loop ----

    def _routine_slots(self) -> list[tuple[Routine, datetime]]:
        now = local_now()
        return [(r, r.next_run(now, self.routine_runs.get(r.name))) for r in ROUTINES]

    def _followup_wake(self) -> datetime | None:
        """When the loop should wake for a scheduled task: its due time,
        pushed past a retry back-off."""
        due = followups.next_due()
        if due is None:
            return None
        if self._followup_retry_at:
            due = max(due, self._followup_retry_at)
        return due

    def _due_tasks(self) -> list[dict]:
        if self._followup_retry_at and local_now() < self._followup_retry_at:
            return []
        return followups.due_now()

    def _followups_ready(self) -> bool:
        return bool(self._due_tasks())

    async def _sleep_until_due(self):
        # Cleared before planning, so a change that lands while we plan
        # still wakes the wait below instead of being lost.
        self._changed.clear()
        candidates = [self.next_wake(), *(slot for _, slot in self._routine_slots())]
        followup = self._followup_wake()
        if followup is not None:
            candidates.append(followup)
        seconds = (min(candidates) - local_now()).total_seconds()
        if seconds > 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._changed.wait(), seconds)

    async def run(self, agent):
        self._loop = asyncio.get_running_loop()
        followups.on_change = self.poke
        while True:
            try:
                await self._sleep_until_due()
                for routine, slot in self._routine_slots():
                    if slot <= local_now():
                        await self.run_routine(agent, routine)
                if local_now() >= self.next_wake() or self._followups_ready():
                    await self.beat(agent)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"Heartbeat error: {e!r}")
                # A persistent fault retries once a minute, not in a tight loop.
                await asyncio.sleep(60)

    def prompt_section(self) -> str:
        """What the last full heartbeat did, for the system prompt: a chat
        can then build on the agent's own background work. Empty during a
        beat or routine, whose prompt carries it already."""
        if _unprompted.get() or not (self.last_full_reply and self.last_full_beat):
            return ""
        return f"Your last heartbeat ({self.last_full_beat:%a %H:%M}), working on your own, did: {self.last_full_reply}"

    def _context_lines(self, calendar: str | None = None) -> list[str]:
        """What every beat, triage and routine is told first. `calendar` is
        calendar_tool.upcoming()'s listing: beats and triage pass it,
        routines (whose playbooks read the calendar themselves) don't."""
        now = local_now()
        lines = [
            f"[Heartbeat · {now:%a %d %b, %H:%M} · every {self.interval} min]",
            f"The user last messaged: {ago(chat_log.last_user_time())}.",
            f"You last reached out to them: {ago(outreach.last_posted_at)}.",
            f"Chat open on one of their devices right now: {'yes' if outreach.listening() else 'no'}.",
        ]
        if self.last_full_reply and self.last_full_beat:
            lines.append(f"Your last heartbeat ({self.last_full_beat:%a %H:%M}) did: {self.last_full_reply}")
        recent = chat_log.recent_proactive(5)
        if recent:
            lines.append("Your last messages to them (never repeat these):")
            lines += [f"- [{t['day'][5:]} {t['time']}] {t['text'][:200]}" for t in recent]
        questions = chat_log.unanswered()
        if questions:
            lines.append(
                "Questions you asked them that are still unanswered (follow up "
                "only if it still matters; never send the same question twice):"
            )
            for q in questions:
                offered = f" [offered: {' / '.join(q['options'])}]" if q.get("options") else ""
                lines.append(f"- {q['at']:%a %H:%M} ({ago(q['at'])}): {q['text'][:200]}{offered}")
        if calendar is not None:
            lines.append(f"Their calendar, today and tomorrow:\n{calendar or '(nothing on)'}")
        return lines

    def _beat_prompt(self, agent, reason: str | None, due: list[dict], calendar: str | None = None) -> str:
        lines = self._context_lines(calendar)
        if due:
            lines.append("Scheduled tasks due now:")
            for i in due:
                lines.append(f"- {followups.describe(i)}")
                if i.get("every"):
                    lines.append(f"  Your last run of it: {i.get('last') or '(this is the first run)'}")
            lines.append(
                "Do each one now with your tools: look, and act or reply where "
                "it's needed, don't just report (a check-in with the user is a "
                "send_message; one message can cover several). After this beat "
                "one-offs are closed and repeating ones rebooked, with your reply "
                "kept as the note for their next run, so say where things stand. "
                "cancel a repeating one only when the user has said stop or the "
                "job is finished."
            )
        if reason:
            lines.append(f"You asked to be woken for this: {reason}")
        return "\n".join(lines) + "\n\n" + agent.housekeeping_prompt + "\n\n" + BEAT_DIRECTIVE

    async def _triage(self, agent, calendar: str | None = None) -> tuple[bool, str]:
        """The cheap pre-check: (act, reason). Fails open: if the model can't
        answer, the beat runs."""
        if self.last_full_beat is None or local_now() - self.last_full_beat > TRIAGE_STALE:
            return True, "no full beat for a while"
        recent = [
            m for m in agent.str_mem.get_memory()[1:]
            if m.get("role") in ("user", "assistant") and (m.get("content") or "").strip()
        ][-12:]
        conversation = "\n".join(f"{m['role']}: {m['content'][:300]}" for m in recent)
        content = "\n".join([
            *self._context_lines(calendar),
            f"Last full run: {ago(self.last_full_beat)}.",
            "",
            "Core memory:", core_memory.read() or "(empty)",
            "",
            followups.prompt_section() or "No open follow-ups.",
            "",
            "Recent conversation:", conversation or "(none)",
        ])
        message = await agent.call_model(
            agent.model,
            [
                {"role": "system", "content": TRIAGE_PROMPT.format(stale=int(TRIAGE_STALE.total_seconds() // 3600))},
                {"role": "user", "content": content},
            ],
            format=TRIAGE_FORMAT,
        )
        verdict = parse_json(getattr(message, "content", None))
        if verdict is None:
            print(f"Heartbeat: unreadable triage {getattr(message, 'content', None)!r:.200}")
            return True, "triage unavailable"
        act = verdict.get("act")
        # "false" as a string is still a no.
        act = act.strip().lower() == "true" if isinstance(act, str) else bool(act)
        return act, str(verdict.get("reason") or "").strip() or "no reason given"

    def _record_beat(self, text: str, skipped: bool, log: bool = True):
        if log:
            # Beats never pass through /chat, so they are logged here, marked so
            # the chat UI never shows them as a reply.
            chat_log.append_log("Amadeus", f"{chat_log.HOUSEKEEPING_MARK} {text}")
        self.last_beat = {"at": local_now().isoformat(timespec="minutes"), "reply": text, "skipped": skipped}
        outreach.broadcast({"type": "heartbeat"})

    async def beat(self, agent):
        # A booked beat leaves the regular pace alone; a regular one is
        # rescheduled first, so a beat that fails can't fire again at once.
        # A set_heartbeat call during the beat reschedules on top of this.
        reason = self._take_due_wakes()
        if local_now() >= self.next_beat_at:
            self.next_beat_at = local_now() + timedelta(minutes=self.interval)
        print("Heartbeat: beat" + (" (booked)" if reason else ""))
        await self._maybe_consolidate(agent)
        await self._maybe_review_memory(agent)

        started = local_now()
        due = self._due_tasks()
        if quiet_now() and not reason and not due:
            # Not logged: one line per beat all night says nothing.
            return self._record_beat(f"skipped: quiet hours ({quiet_label()})", skipped=True, log=False)
        # Fetched only for a beat that gets this far (not one skipped for
        # quiet hours), in a worker thread: gog is a subprocess.
        calendar = await asyncio.to_thread(calendar_tool.upcoming)
        if TRIAGE and not reason and not due:
            act, why = await self._triage(agent, calendar)
            if not act:
                print(f"Heartbeat: skipped by triage ({why})")
                return self._record_beat(f"skipped: {why}", skipped=True)

        prompt = self._beat_prompt(agent, reason, due, calendar)
        reply = await self._run_unprompted(agent, prompt)
        if reply == agent.UNREACHABLE_REPLY:
            # Leave the tasks due and come back in a few minutes.
            self._followup_retry_at = local_now() + FOLLOWUP_RETRY
        else:
            self._followup_retry_at = None
            followups.mark_ran([i["id"] for i in due], reply, started)
            self.last_full_beat = local_now()
            self.last_full_reply = reply.strip()[:NOTE_CHARS]
            self._save()
        self._record_beat(reply, skipped=False)

    async def _run_unprompted(self, agent, prompt: str, post_reply: bool = False) -> str:
        """Run the full agent on `prompt` without touching the conversation,
        then keep only what it sent the user. `post_reply` sends the reply
        itself as a message (routines)."""
        sent = []
        token = outreach.collecting.set(sent)
        unprompted = _unprompted.set(True)
        booked_before = {i["id"] for i in followups.open_items()}
        try:
            # Always the full agent, whatever the panel's chat mode: a beat
            # needs memory, messaging and its own pacing tools. No memory
            # lookup either: the prompt is the same every time, so it would
            # recall the same things every time.
            reply = await agent.chat(prompt, mode="full", commit=False, recall=False)
            if post_reply and reply != agent.UNREACHABLE_REPLY:
                if reply.strip().strip(".*`").upper() == ROUTINE_SKIP:
                    print("Heartbeat: routine skipped, already sent today")
                else:
                    await asyncio.to_thread(outreach.post, reply, push=True)
            await self._back_promises(agent, sent, booked_before)
        finally:
            _unprompted.reset(unprompted)
            outreach.collecting.reset(token)
        await agent.remember_sent(sent)
        return reply

    @staticmethod
    async def _back_promises(agent, sent: list, booked_before: set):
        """One nudge, at most, when a message this run sent promises later
        action and the run booked nothing. A message held back (quiet hours)
        was never sent, so it promised nothing. The nudge's own reply is
        discarded: the beat's log line stays the beat's."""
        promised = [text for _, text in sent if PROMISE.search(text)]
        if not promised or {i["id"] for i in followups.open_items()} - booked_before:
            return
        print("Heartbeat: a sent message promises later action with nothing booked — nudging.")
        quotes = "; ".join(f"«{text[:300]}»" for text in promised)
        await agent.chat(PROMISE_CHECK.format(quotes=quotes), mode="full", commit=False, recall=False)

    async def run_routine(self, agent, routine: Routine):
        # Marked before it runs: a routine that fails is reported, not retried
        # every minute for the rest of its grace window.
        self.routine_runs[routine.name] = local_now().date().isoformat()
        self._save()
        print(f"Heartbeat: {routine.label}")
        # With what it has already sent: the agent sometimes delivers a brief
        # itself from a booked beat (an early alarm, say), and the routine
        # then sent the same brief a second time.
        prompt = "\n".join(self._context_lines()) + "\n\n" + ROUTINE_PROMPT.format(
            label=routine.label, label_lower=routine.label.lower(), skill=routine.skill, skip=ROUTINE_SKIP,
        )
        await self._run_unprompted(agent, prompt, post_reply=True)

    async def _maybe_consolidate(self, agent):
        last_user = chat_log.last_user_time()
        if last_user and local_now() - last_user < CONSOLIDATE_AFTER_IDLE:
            return  # mid-conversation

        today = local_now().date()
        done = self.consolidated
        unseen, turns = [], []
        for day in self._days_to_consolidate(done.get("date"), today):
            # The last pass's day is read from where it stopped; later days
            # whole. A day with no log adds nothing (and no heading).
            turns = chat_log.read_log(day=day)
            seen = done.get("turns", 0) if day.isoformat() == done.get("date") else 0
            unseen += [{**t, "day": day.isoformat()} for t in turns[seen:]]
        # `turns` is now today's: the next pass starts from its end.
        ratings, total_ratings = feedback.since(self.feedback_seen)
        if not any(t["role"] == "user" for t in unseen) and not ratings:
            return

        summary = await sleep_time.consolidate(agent, unseen, ratings)
        at = local_now().isoformat(timespec="minutes")
        if summary.startswith("skipped"):
            # A pass that failed (model unreachable, unreadable answer) hasn't
            # read anything: those turns stay unseen for the next beat. Marking
            # them read anyway lost that stretch of conversation for good.
            self.consolidated = {**done, "summary": summary, "at": at}
        else:
            self.consolidated = {"date": today.isoformat(), "turns": len(turns), "summary": summary, "at": at}
            self.feedback_seen = total_ratings
        self._save()

    async def _maybe_review_memory(self, agent):
        """Once a week, while the user is quiet. A review that didn't run
        (model unreachable) is tried again on the next quiet beat."""
        if not MEMORY_REVIEW:
            return
        last_user = chat_log.last_user_time()
        if last_user and local_now() - last_user < CONSOLIDATE_AFTER_IDLE:
            return  # mid-conversation
        last = _parse(self.memory_review.get("at"))
        if last and local_now() - last < MEMORY_REVIEW_EVERY:
            return
        summary = await memory_review.review(agent)
        if summary.startswith("skipped"):
            print(f"[memory review] {summary}")
            return
        self.memory_review = {"at": local_now().isoformat(timespec="minutes"), "summary": summary}
        self._save()

    @staticmethod
    def _days_to_consolidate(last: str | None, today: date) -> list[date]:
        """The days since the last pass, oldest first, that one included (its
        late-night tail may be unread) and at most CONSOLIDATE_LOOKBACK_DAYS.
        No pass on record (or an unreadable date) means today only."""
        try:
            first = date.fromisoformat(last) if last else today
        except ValueError:
            first = today
        first = min(max(first, today - timedelta(days=CONSOLIDATE_LOOKBACK_DAYS - 1)), today)
        return [first + timedelta(days=n) for n in range((today - first).days + 1)]

    # ---- for the settings panel and dashboard ----

    def snapshot(self) -> dict:
        upcoming = followups.next_due()
        return {
            "interval_minutes": self.interval,
            "min_interval": MIN_INTERVAL,
            "max_interval": MAX_INTERVAL,
            "agent_min_interval": AGENT_MIN_INTERVAL,
            "agent_can_adjust": self.agent_can_adjust,
            "next_beat_at": self.next_wake().isoformat(timespec="seconds"),
            "wake_reason": self.wake_reason,
            "wakes": [{"at": _iso(w["at"]), "reason": w["reason"]} for w in self.wakes],
            "request": self.request,
            "last_change": self.last_change,
            "last_beat": self.last_beat,
            "last_full_beat": _iso(self.last_full_beat),
            "triage": TRIAGE,
            "quiet_hours": quiet_label(),
            "next_followup": _iso(upcoming),
            "consolidated": self.consolidated,
            "memory_review": self.memory_review,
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
