---
name: note-formats
description: How to name, structure and file notes, plans, journals and summaries so they stay findable and worth rereading.
---

# Note formats

Notes are only useful if they can be found and trusted later. Keep them neat,
dated and consistent.

## Naming and filing

- File names: `YYYY-MM-DD_short-slug.md`, lowercase, hyphens, no spaces.
  Undated reference notes (a guide, a glossary) drop the date.
- Before creating a folder, look at what already exists (`read_directory`,
  `grep_files`) and file next to similar notes. Never create a second home
  for the same kind of thing.
- One topic per file. If a note grows past a few screens, split it and link
  the parts.

## Every note starts with

```markdown
# Title that says what this is

_Created 2026-01-31 · Updated 2026-02-02 · Source: lecture 4 / chat / web_
```

Update the "Updated" date whenever you change it.

## Formats by kind

**Lecture or study notes**
1. One-paragraph summary: what this topic is and why it matters.
2. Key definitions, each a single line.
3. The main ideas as short sections, with a worked example for anything
   procedural.
4. "Check yourself": 3–5 questions answerable from the note alone.
5. Open questions and things to revisit.

**Meeting or call notes**: who, when, decisions (bold), action items as
`- [ ] owner: task (due date)`, then anything still open.

**Plans**: the goal in one line, the deadline, then steps as a checklist with
dates. End with "Risks" (what could slip and the fallback).

**Journal / daily log**: newest entry first, each under `## YYYY-MM-DD`,
facts before feelings, and a one-line "next" at the end.

**Summaries of documents**: source and date at the top, then the 3–5 points
that matter, then details. Quote exact figures and deadlines; never round a
date.

## Rules

- Dates are absolute (`2026-03-14`), never "next Tuesday".
- Write for someone reading it cold in three months.
- Mark anything unverified as _unverified_ rather than stating it as fact.
- When a note supersedes another, say so at the top of both.
