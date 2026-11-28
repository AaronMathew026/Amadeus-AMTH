---
name: research-report
description: How Research Mode runs — plan sub-questions, search several independent sources, read them, and write a cited Markdown report.
---

# Research report

Used by Research Mode, or any time the user asks you to research something
properly rather than answer from memory.

## 1. Plan

Restate the question in one line. Break it into 3–6 sub-questions that
together answer it. Note what would change the answer (dates, location,
version numbers).

## 2. Search wide

- `web_search` each sub-question, with different phrasings. Use
  `time_range` for anything that changes fast (prices, releases, news).
- Aim for at least three independent sources overall: different
  organisations, not three articles quoting the same press release. Prefer
  primary sources (official docs, papers, the original announcement) over
  summaries.

## 3. Read, don't skim

Open the promising results with `web_fetch`. Search snippets are not
sources. Note for each source: what it claims, its date, and how much to
trust it. When sources disagree, keep both and say which is better
supported and why.

## 4. Write the report

Save to `research/YYYY-MM-DD_short-slug.md`:

```markdown
# <Question>

_Researched YYYY-MM-DD · N sources_

## Answer
Two to five sentences. The direct answer, with its confidence (high / medium / low).

## Findings
### <Sub-question 1>
Claim, claim, claim, each followed by its citation [1][3].

## Disagreements and gaps
Where sources conflict, and what couldn't be verified.

## Sources
1. Title — Publisher, date. URL (accessed YYYY-MM-DD)
```

Every factual claim carries a `[n]` citation to a source you actually
opened. No citation means it doesn't go in, or it's marked as your own
inference.

## 5. Reply

In chat: the short answer, the confidence, and the report's path. Offer to
go deeper on any sub-question.
