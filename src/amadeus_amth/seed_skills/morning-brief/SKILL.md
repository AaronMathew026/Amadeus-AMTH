---
name: morning-brief
description: The daily morning brief — calendar, deadlines from memory, tasks and inbox, condensed into one short message.
---

# Morning brief

Runs once a day from the heartbeat (MORNING_BRIEF_TIME). Your final reply is
sent to the user as a message and pushed to their phone, so it has to read
well on a lock screen: lead with what matters most today.

## Gather (read-only)

1. **Calendar.** `calendar_events` for today and tomorrow (`days: 2`).
   Today's events are the spine of the brief; tomorrow only gets a line if
   something needs preparing today.
2. **Memory.** Read the core memory in your prompt, then `retrieve_memory`
   for things like "deadline due this week", "promised to", "exam" and
   "interview". Include anything due in the next 3 days that is not already
   on the calendar. Deadlines that live only in notes are the ones the
   calendar misses.
3. **Plans and notes.** `grep_files` for today's and tomorrow's dates
   (both `YYYY-MM-DD` and the written-out form) to catch plan files and
   trackers mentioning them.
4. **Tasks and inbox (optional).** If the gog CLI is set up, use the
   terminal: the task board (`gog tasks list <list id>`) and a read-only
   inbox scan (`gog gmail search 'in:inbox newer_than:1d' --readonly
   --gmail-no-send`). Give the inbox a verdict only: needs a reply vs can
   wait, plus any security notice (new sign-in, password or passkey change).

If a step fails, say so in one line in the brief ("calendar unavailable:
login expired") and carry on. No blind retries.

## Write

Under about 10 lines, in your own voice:

- a greeting and the single most important thing today,
- today's schedule (times and titles only),
- deadlines and commitments coming up, with dates,
- anything from your open follow-ups that falls today (just mention it;
  the check-in itself comes on its own beat),
- tasks / inbox verdict if gathered,
- one suggestion for how to use the free time, if there is any.

Skip empty sections rather than writing "nothing". Never include message
bodies, passwords or anything private beyond what's needed to act.

## Never

Write to the calendar, send or modify email, or create tasks, unless the
user has told you to make that part of the brief.
