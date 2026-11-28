"""Core memory: a short note that is always in Amadeus's context.

Long-term memory (lt_memory.py) is a big store searched by similarity, so a
fact only shows up when the current message happens to be about it. Core
memory is the opposite: a few paragraphs, pinned into every system prompt, for
what should never have to be looked up: who the user is right now, what they're
working towards, this week's deadlines, open promises.

It is a plain Markdown file in the workspace (CORE_MEMORY.md). Sleep-time
consolidation rewrites it while the user is away, and the agent can edit it with
its ordinary file tools at any time.
"""

from ..tools.workspace_tool import WORKSPACE_ROOT

CORE_MEMORY_PATH = WORKSPACE_ROOT / "CORE_MEMORY.md"

# Every character here is sent with every message, so it stays small.
CORE_MEMORY_LIMIT = 3000


def read() -> str:
    try:
        return CORE_MEMORY_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write(text: str):
    """Replace core memory, keeping the previous version as CORE_MEMORY.md.bak
    so a bad rewrite can be undone by hand."""
    old = read()
    if old:
        CORE_MEMORY_PATH.with_suffix(".md.bak").write_text(old + "\n", encoding="utf-8")
    CORE_MEMORY_PATH.write_text(text.strip() + "\n", encoding="utf-8")


def prompt_section() -> str:
    """Core memory as it goes into the system prompt."""
    text = read()
    if len(text) > CORE_MEMORY_LIMIT:
        text = text[:CORE_MEMORY_LIMIT] + "\n[cut here: CORE_MEMORY.md is over its limit, tighten it]"
    return (
        "Core memory: your pinned notes, always in context (CORE_MEMORY.md in "
        f"your workspace; edit it with the file tools and keep it under "
        f"{CORE_MEMORY_LIMIT} characters). It is rewritten while the user is away, "
        "but fix anything wrong in it the moment you notice.\n"
        + (text or "(empty so far)")
    )
