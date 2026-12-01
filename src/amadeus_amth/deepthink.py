"""DeepThink: several independent drafts, a judge, and a retry when the
judge isn't satisfied.

For questions where one pass is likely to slip (a proof, a tricky
algorithm, a decision with trade-offs):

  1. Drafters answer in parallel, each from a different angle (ANGLES).
  2. A judge reads every draft, checks the reasoning and returns a verdict:
     "accept", or "retry" with a critique of what is wrong or missing.
  3. On "retry" the drafters go again with that critique, up to MAX_ROUNDS.
  4. Once accepted (or out of rounds) the final reply is written from the
     best of the drafts plus the judge's notes, streamed to the user like
     any other reply.

No tools: this is a thinking mode. Anything that needs files, the terminal
or the web belongs to the full agent or Research Mode.
"""

import asyncio

from .structured import parse_json

ANGLES = (
    "Work from first principles: derive the answer step by step and check each step before moving on.",
    "Be the skeptic: hunt for the trap, the edge case or the hidden assumption that breaks the obvious answer, then answer.",
    "Be practical: give the answer someone can act on, grounded in a concrete example or worked case.",
)
MAX_ROUNDS = 2

DRAFT_PROMPT = (
    "DeepThink drafter. Answer the user's last message as well as you can. "
    "Approach: {angle} Show your reasoning, then your answer. This is a "
    "draft for review, not the reply the user sees.{critique}"
)

JUDGE_PROMPT = (
    "DeepThink judge. Below are {n} independent drafts answering the user's "
    "last message. Check each one's reasoning for errors, gaps and unsupported "
    "claims, and compare them. Return JSON: \"verdict\" is \"accept\" if at "
    "least one draft (or a combination) is correct and complete enough to "
    "answer from, otherwise \"retry\"; \"critique\" says precisely what is "
    "wrong or missing, and which draft is strongest and why.\n\n{drafts}"
)

JUDGE_FORMAT = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["accept", "retry"]},
        "critique": {"type": "string"},
    },
    "required": ["verdict", "critique"],
}

FINAL_PROMPT = (
    "Now write your reply to the user. Use the drafts and the reviewer's "
    "notes below, keep what is correct, fix what the reviewer flagged, and "
    "answer as yourself, in your voice from SOUL.md. Don't mention drafts or "
    "reviewers.\n\n"
    "{drafts}\n\nReviewer's notes: {critique}"
)


def _numbered(drafts: list[str]) -> str:
    return "\n\n".join(f"--- Draft {n} ---\n{draft}" for n, draft in enumerate(drafts, 1))


async def _draft(agent, model, context, angle, critique) -> str:
    note = f"\n\nAn earlier round was rejected. Reviewer's critique: {critique}" if critique else ""
    message = await agent.call_model(
        model, context + [{"role": "user", "content": DRAFT_PROMPT.format(angle=angle, critique=note)}]
    )
    return (message.content or "").strip() if message is not None else ""


async def _judge(agent, model, context, drafts) -> dict:
    message = await agent.call_model(
        model,
        context + [{"role": "user", "content": JUDGE_PROMPT.format(n=len(drafts), drafts=_numbered(drafts))}],
        format=JUDGE_FORMAT,
    )
    review = parse_json(getattr(message, "content", None))
    if review is None:
        # A judge that can't be read shouldn't throw the drafts away.
        print(f"[deepthink] Unreadable review: {getattr(message, 'content', None)!r:.300}")
        return {"verdict": "accept", "critique": "(no review available)"}
    return review


async def run(agent, model, context, preview) -> str | None:
    """The DeepThink reply to the conversation in `context`, or None if the
    model produced nothing at all."""
    critique, drafts = "", []
    for round_number in range(1, MAX_ROUNDS + 1):
        preview.status(f"deepthink: {len(ANGLES)} drafts, round {round_number}")
        drafts = await asyncio.gather(*(_draft(agent, model, context, a, critique) for a in ANGLES))
        drafts = [d for d in drafts if d]
        if not drafts:
            return None

        preview.status("deepthink: reviewing the drafts")
        review = await _judge(agent, model, context, drafts)
        critique = review.get("critique", "")
        print(f"[deepthink] round {round_number}: {review.get('verdict')} ({critique[:120]!r})")
        if review.get("verdict") != "retry":
            break

    final = await agent.call_model(
        model,
        context + [{"role": "user", "content": FINAL_PROMPT.format(drafts=_numbered(drafts), critique=critique)}],
        preview=preview,
    )
    return (final.content if final is not None else "") or drafts[0]
