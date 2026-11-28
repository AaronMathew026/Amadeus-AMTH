---
name: weekly-planner
description: Build a calendar-aware plan for a week — fixed commitments first, then deadlines and focus work placed in the real free time.
---

# Weekly planner

Use for "plan my week", in the Sunday digest, or when a week's plan needs
redoing after something changes.

## Steps

1. **Fixed commitments.** `calendar_events` for the week (`start` = the
   Monday, `days: 7`). These don't move.
2. **What has to happen.** Deadlines and commitments from core memory,
   `retrieve_memory` ("deadline", "due", "exam", "submit") and plan files.
   For each: what it is, when it's due, roughly how many hours it needs.
3. **Routine.** If the user keeps a routine or timetable file, `grep_files`
   for it and respect it (sleep, meals, exercise and regular sessions count
   as fixed too).
4. **Free blocks.** List the gaps between commitments per day, ignoring
   anything shorter than 45 minutes.
5. **Place the work.** Earliest deadline and biggest task first. Put deep
   work in the longest morning blocks, admin in short gaps, and finish every
   deadline at least a day early. Leave one block per day unplanned as slack.
6. **Check it's realistic.** No day over about 6 hours of planned work on
   top of commitments. If it doesn't fit, say what has to give and offer a
   choice rather than overpacking.

## Output

A table per day: time, block, what to do. Underneath, deadlines with their
dates, then risks. Save it as `YYYY-MM-DD_week-plan.md` (the Monday's date)
with the other plans.

## Calendar writes

The plan is a proposal. Offer to add focus blocks to the calendar, but only
write to it when the user says yes; calendar_events itself is read-only.
