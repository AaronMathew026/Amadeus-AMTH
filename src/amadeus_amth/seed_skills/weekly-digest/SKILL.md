---
name: weekly-digest
description: The Sunday-evening digest — what happened this week, what's coming next week, and a calendar-aware plan for it.
---

# Weekly digest

Runs on Sunday evening from the heartbeat (WEEKLY_DIGEST_TIME). The final
reply is sent to the user as a message, so keep it skimmable; the full
version goes in a file.

## Look back (the last 7 days)

- `list_files chat_logs` and read the last seven daily logs. Skip lines
  marked `(housekeeping beat)`; they're your own sweeps.
- Scheduled tasks done this week (in your instructions, and their outcomes).
- Plans, journals and notes changed this week (`grep_files` for this week's
  dates; `list_files` in the folders where plans live).
- Core memory: what was due this week, and did it happen?

Pull out what got done, what slipped, decisions made, and anything the user
said they'd do and hasn't yet.

## Look ahead (Monday to Sunday)

- `calendar_events` with `start: "monday"`, `days: 7`.
- `retrieve_memory` for deadlines, exams, interviews and commitments next week.
- Then follow skills/weekly-planner/SKILL.md to build next week's plan.

## Save and send

1. Save the full digest as `YYYY-MM-DD_weekly-digest.md` (Sunday's date)
   next to other plans and reports, following skills/note-formats/SKILL.md:
   *This week* (done, slipped, decisions), *Next week* (the planner's
   day-by-day plan), *Watch list* (risks and open loops).
2. Update core memory with next week's key dates.
3. Reply with the short version, under about 12 lines: one line on the
   week, the 2–3 biggest things next week with days, one suggestion, and
   the path to the full file.
