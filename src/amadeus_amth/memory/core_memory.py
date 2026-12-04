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

from ..clock import local_now
from ..tools.workspace_tool import WORKSPACE_ROOT

CORE_MEMORY_PATH = WORKSPACE_ROOT / "CORE_MEMORY.md"
# Earlier versions, newest last by name. One .bak wasn't enough: two bad
# rewrites in a row (consolidation runs on every quiet beat) and the good
# version was gone.
HISTORY_DIR = WORKSPACE_ROOT / "state" / "core_memory_history"
HISTORY_KEEP = 10

# Every character here is sent with every message, so it stays small.
CORE_MEMORY_LIMIT = 3000


def read() -> str:
    try:
        return CORE_MEMORY_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def write(text: str):
    """Replace core memory. The previous version is kept as CORE_MEMORY.md.bak
    and in HISTORY_DIR (the last HISTORY_KEEP), so a bad rewrite, or several,
    can be undone by hand."""
    old = read()
    if old:
        CORE_MEMORY_PATH.with_suffix(".md.bak").write_text(old + "\n", encoding="utf-8")
        _keep_version(old)
    CORE_MEMORY_PATH.write_text(text.strip() + "\n", encoding="utf-8")


def history() -> list:
    """The kept versions' paths, oldest first."""
    return sorted(HISTORY_DIR.glob("CORE_MEMORY-*.md")) if HISTORY_DIR.is_dir() else []


def _keep_version(text: str):
    kept = history()
    if kept and kept[-1].read_text(encoding="utf-8").strip() == text:
        return  # already the newest kept version
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    # Microseconds keep two writes in one second apart, and the names in
    # time order when sorted.
    (HISTORY_DIR / f"CORE_MEMORY-{local_now():%Y%m%d-%H%M%S-%f}.md").write_text(text + "\n", encoding="utf-8")
    for old in history()[:-HISTORY_KEEP]:
        old.unlink()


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
