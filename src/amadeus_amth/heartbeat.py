"""The heartbeat: what Amadeus does while nobody is talking to it.

One loop in the background, four jobs:

  * beats      every `interval` minutes the agent may wake, look around and
               decide whether anything is worth doing or messaging the user
               about (outreach.py). Most beats have nothing to do, so a beat
               first asks one cheap, tool-free question ("is there anything
               here worth a full run?") and only then runs the full agent.
               In quiet hours a beat is skipped unless the agent booked it.
  * follow-ups check-ins the agent scheduled for itself (followups.py). The
               loop wakes when one falls due and hands it to that beat, so
               "how did the interview go?" arrives on time instead of on the
               next hourly beat that happens to remember it.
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
through set_heartbeat / wake_me_in (tools/heartbeat_tool.py). A watch
(watch_every) is a booked beat that books itself again every N minutes until
stop_watch: "check the Claude session every 5 minutes until I say stop". Each
run is handed what the previous run did, since beats don't keep their own
conversation. When the panel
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
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import chat_log, feedback, followups, outreach
from .clock import TIMEZONE, ago, coerce, local_now, quiet_ends_at, quiet_label, quiet_now  # noqa: F401 (re-exported)
from .memory import core_memory, sleep_time
from .structured import parse_json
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

# A routine missed while the server was down still runs if it comes back
# within this window; later than that, a morning brief is no use.
ROUTINE_GRACE = timedelta(hours=3)

# The pre-check before a full beat. BEAT_TRIAGE=0 runs every beat in full.
TRIAGE = (os.getenv("BEAT_TRIAGE") or "1").strip().lower() not in ("0", "false", "no", "off")
# However quiet things look, a full beat runs at least this often, so
# housekeeping still happens.
TRIAGE_STALE = timedelta(hours=6)
# How much of a beat's log line is handed to the next beat (and of a watch
# run's to the next run of that watch).
NOTE_CHARS = 600
# How long to wait before retrying a due follow-up after the model was unreachable.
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
    "You decide whether this heartbeat needs a full run of the assistant (with "
    "tools) or can be skipped. Full runs cost time and money, and most beats "
    "should be skipped. Act only when something specific needs doing or "
    "checking now: a deadline or event within about a day that the user may "
    "need reminding of, something the assistant promised to do or check, a job "
    "it left running, or news the user would clearly want now. Don't act just "
    "to tidy up, say hello, or repeat something already sent. If the last full "
    "run was more than {stale} hours ago, act anyway so housekeeping happens.\n"
    'Return JSON: {{"act": true or false, "reason": "a few words"}}.'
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
        # When a beat last ran the full agent (not skipped by triage).
        self.last_full_beat = _parse(state.get("last_full_beat"))
        # What that beat did, its log line: beats run on a throwaway copy of
        # the conversation, so this is how the next beat knows.
        self.last_full_reply = state.get("last_full_reply") or ""

        self.next_beat_at = local_now() + timedelta(minutes=self.interval)
        # Beats booked with wake_me_in, [{"at", "reason"}], soonest first. Kept
        # apart from the regular pace: a booking used to be just an earlier
        # next_beat_at plus a reason, so the next hourly beat picked the reason
        # up early. A 05:45 booking made at 01:00 ran in full at 02:00, in
        # quiet hours, booked itself again, and so on every hour all night.
        # Saved, so a restart doesn't forget them.
        # A watch also carries "id", "every" (minutes) and "last" (what its
        # previous run did); it is rebooked instead of used up.
        self.wakes = [
            {**w, "at": at, "reason": str(w.get("reason") or "")}
            for w in state.get("wakes") or []
            if isinstance(w, dict) and (at := _parse(w.get("at")))
            # One that fell due hours ago, while the server was down, is no
            # use any more (a "05:45 pre-wake" at noon); same grace as routines.
            # A watch stands until stopped, so it just runs on the next pass.
            and (w.get("every") or at + ROUTINE_GRACE > local_now())
        ]
        self.wakes.sort(key=lambda w: w["at"])
        self.last_beat = None     # {"at", "reply", "skipped"}
        self._followup_retry_at = None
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
            "feedback_seen": self.feedback_seen,
            "last_full_beat": _iso(self.last_full_beat),
            "last_full_reply": self.last_full_reply,
            "wakes": self._wakes_out(),
        }
        STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")

    def _wakes_out(self) -> list[dict]:
        return [{**w, "at": _iso(w["at"])} for w in self.wakes]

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
        reason = reason or "booked with wake_me_in"
        near = next(
            (w for w in self.wakes if not w.get("every") and abs(w["at"] - at) <= self.WAKE_MERGE), None
        )
        if near is not None:
            near["at"], near["reason"] = min(near["at"], at), reason
        else:
            self.wakes.append({"at": at, "reason": reason})
        self.wakes.sort(key=lambda w: w["at"])
        self._changed_now()
        return min(at, near["at"]) if near else at

    def watch(self, minutes: int, task: str) -> dict:
        """A standing order: a booked beat every `minutes` with `task` read
        back, until stop_watch. The first run is `minutes` from now."""
        w = {"id": secrets.token_hex(3), "at": local_now() + timedelta(minutes=minutes),
             "reason": task.strip(), "every": minutes, "last": ""}
        self.wakes.append(w)
        self.wakes.sort(key=lambda w: w["at"])
        self._changed_now()
        return w

    def stop_watch(self, watch_id: str) -> dict:
        w = next((w for w in self.watches() if w["id"] == watch_id.strip()), None)
        if w is None:
            raise ValueError(f"there is no watch with id '{watch_id}'.")
        self.wakes.remove(w)
        self._changed_now()
        return w

    def watches(self) -> list[dict]:
        return [w for w in self.wakes if w.get("every")]

    def prompt_section(self) -> str:
        """The standing watches, for the system prompt, so a chat knows what
        is set and what the last run found."""
        if not self.watches():
            return ""
        lines = []
        for w in self.watches():
            line = f"- [{w['id']}] every {w['every']} min, next {w['at']:%H:%M}: {w['reason']}"
            if w.get("last"):
                line += f"\n  Last run: {w['last'][:300]}"
            lines.append(line)
        return (
            "Your standing watches (watch_every / stop_watch). Each runs as a "
            "heartbeat on its own schedule until stopped:\n" + "\n".join(lines)
        )

    @property
    def wake_reason(self) -> str | None:
        """The reason of the soonest booked beat, or None when none is booked."""
        return self.wakes[0]["reason"] if self.wakes else None

    def _take_due_wakes(self) -> list[dict]:
        """Every booking whose time has come. One-offs are removed; watches
        are rebooked `every` minutes from now."""
        now = local_now()
        due = [w for w in self.wakes if w["at"] <= now]
        if not due:
            return []
        for w in due:
            if w.get("every"):
                w["at"] = now + timedelta(minutes=w["every"])
        self.wakes = [w for w in self.wakes if w["at"] > now]
        self.wakes.sort(key=lambda w: w["at"])
        self._save()
        return due

    def next_wake(self) -> datetime:
        """When the next beat of any kind runs: the regular one or a booking."""
        return min([self.next_beat_at, *(w["at"] for w in self.wakes[:1])])

    # ---- the loop ----

    def _routine_slots(self) -> list[tuple[Routine, datetime]]:
        now = local_now()
        return [(r, r.next_run(now, self.routine_runs.get(r.name))) for r in ROUTINES]

    def _followup_wake(self) -> datetime | None:
        """When the loop should wake for a follow-up: its due time, pushed past
        quiet hours and past a retry back-off."""
        due = followups.next_due()
        if due is None:
            return None
        due = max(due, quiet_ends_at(max(due, local_now())))
        if self._followup_retry_at:
            due = max(due, self._followup_retry_at)
        return due

    def _followups_ready(self) -> bool:
        now = local_now()
        if quiet_now(now) or (self._followup_retry_at and now < self._followup_retry_at):
            return False
        return bool(followups.due_now(now))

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

    def _context_lines(self) -> list[str]:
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
        return lines

    @staticmethod
    def _wake_lines(wakes: list[dict]) -> list[str]:
        lines = []
        reasons = list(dict.fromkeys(w["reason"] for w in wakes if not w.get("every")))
        if reasons:
            reason = reasons[0] if len(reasons) == 1 else "\n".join(f"- {r}" for r in reasons)
            lines.append(f"You asked to be woken for this: {reason}")
        for w in wakes:
            if w.get("every"):
                lines.append(
                    f"Standing watch [{w['id']}], every {w['every']} min until stopped: {w['reason']}\n"
                    f"Your last run of it: {w.get('last') or '(this is the first run)'}\n"
                    "Do it now, with your tools: look, and act or reply where it's "
                    "needed, don't just report. Your reply is handed to the next run, "
                    "so say where things stand. Call stop_watch only when the user "
                    "has said stop or the job is truly finished."
                )
        return lines

    def _beat_prompt(self, agent, reason: str | None, due: list[dict]) -> str:
        lines = self._context_lines()
        if due:
            lines.append("Follow-ups due now:")
            lines += [f"- {followups.describe(i)}" for i in due]
            lines.append(
                "Check in on these if they still make sense (one message can cover "
                "several), then resolve_followup each one."
            )
        if reason:
            lines.append(reason)
        return "\n".join(lines) + "\n\n" + agent.housekeeping_prompt

    async def _triage(self, agent) -> tuple[bool, str]:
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
            *self._context_lines(),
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
        wakes = self._take_due_wakes()
        reason = "\n".join(self._wake_lines(wakes)) or None
        if local_now() >= self.next_beat_at:
            self.next_beat_at = local_now() + timedelta(minutes=self.interval)
        print("Heartbeat: beat" + (" (booked)" if reason else ""))
        await self._maybe_consolidate(agent)

        if quiet_now() and not reason:
            # Not logged: one line per beat all night says nothing.
            return self._record_beat(f"skipped: quiet hours ({quiet_label()})", skipped=True, log=False)
        due = followups.due_now() if not (self._followup_retry_at and local_now() < self._followup_retry_at) else []
        if TRIAGE and not reason and not due:
            act, why = await self._triage(agent)
            if not act:
                print(f"Heartbeat: skipped by triage ({why})")
                return self._record_beat(f"skipped: {why}", skipped=True)

        prompt = self._beat_prompt(agent, reason, due)
        reply = await self._run_unprompted(agent, prompt)
        if reply == agent.UNREACHABLE_REPLY:
            # Leave the follow-ups due and come back in a few minutes.
            self._followup_retry_at = local_now() + FOLLOWUP_RETRY
        else:
            self._followup_retry_at = None
            followups.mark_surfaced([i["id"] for i in due])
            self.last_full_beat = local_now()
            self.last_full_reply = reply.strip()[:NOTE_CHARS]
            for w in wakes:
                if w.get("every"):
                    w["last"] = f"{local_now():%H:%M} {reply.strip()[:NOTE_CHARS]}"
            self._save()
        self._record_beat(reply, skipped=False)

    async def _run_unprompted(self, agent, prompt: str, post_reply: bool = False) -> str:
        """Run the full agent on `prompt` without touching the conversation,
        then keep only what it sent the user. `post_reply` sends the reply
        itself as a message (routines)."""
        sent = []
        token = outreach.collecting.set(sent)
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
        finally:
            outreach.collecting.reset(token)
        await agent.remember_sent(sent)
        return reply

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

        now = local_now()
        today = now.date().isoformat()
        yesterday = (now.date() - timedelta(days=1)).isoformat()
        turns = chat_log.read_log()
        done = self.consolidated
        if done.get("date") == today:
            unseen = turns[done.get("turns", 0):]
        elif done.get("date") == yesterday:
            # The date rolled over since the last pass: yesterday's tail
            # (a late-night chat after it) still needs reading.
            unseen = chat_log.read_log(day=yesterday)[done.get("turns", 0):] + turns
        else:
            unseen = turns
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
            self.consolidated = {"date": today, "turns": len(turns), "summary": summary, "at": at}
            self.feedback_seen = total_ratings
        self._save()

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
            "wakes": self._wakes_out(),
            "request": self.request,
            "last_change": self.last_change,
            "last_beat": self.last_beat,
            "last_full_beat": _iso(self.last_full_beat),
            "triage": TRIAGE,
            "quiet_hours": quiet_label(),
            "next_followup": _iso(upcoming),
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
