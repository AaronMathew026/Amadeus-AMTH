"""The persona files: who the agent is (IDENTITY.md, SOUL.md) and who it works
for (USER.md).

They are read into the system prompt on every run rather than fetched with a
tool: a tool read sits in the conversation and is lost at the next condense,
so the voice drifted back to generic-assistant.

The agent's name comes from IDENTITY.md too. Nothing else hardcodes it, so the
prompt, the web UI and the phone notifications all agree with the persona
instead of half of them saying "Amadeus" (the software's name) and the other
half saying whatever the persona is called.
"""

import re

from .tools.workspace_tool import WORKSPACE_ROOT

PERSONA_FILES = ("IDENTITY.md", "SOUL.md", "USER.md")

# What the agent goes by until IDENTITY.md names it.
DEFAULT_NAME = "Amadeus"

# "- **Name:** Aemeath ✨ (formerly …)", "Name: Aemeath", "**Name**: Aemeath"
_NAME_LINE = re.compile(r"^[\s>*-]*\**\s*name\s*\**\s*:\s*\**\s*(?P<value>.+)$", re.IGNORECASE | re.MULTILINE)
# Where the name itself stops: an aside in brackets, a dash, a comma.
_NAME_END = re.compile(r"\s*(?:\(|\[|—|–| - |,|;|/).*$")


def read_persona() -> tuple[list[str], list[str]]:
    """The persona files' text, in PERSONA_FILES order, and the names of any
    that are missing or empty."""
    persona, missing = [], []
    for name in PERSONA_FILES:
        try:
            text = (WORKSPACE_ROOT / name).read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            persona.append(text)
        else:
            missing.append(name)
    return persona, missing


def parse_name(identity: str) -> str | None:
    """The name an IDENTITY.md gives, without its markup, emoji or asides."""
    match = _NAME_LINE.search(identity)
    if not match:
        return None
    value = _NAME_END.sub("", match["value"].replace("*", "").replace("_", " "))
    # Keep letters, digits and the punctuation names actually use; drop emoji.
    value = re.sub(r"[^\w .'-]", "", value).strip(" .'-")
    value = re.sub(r"\s+", " ", value)
    return value[:40] or None


def persona_name() -> str:
    try:
        identity = (WORKSPACE_ROOT / "IDENTITY.md").read_text(encoding="utf-8")
    except OSError:
        return DEFAULT_NAME
    return parse_name(identity) or DEFAULT_NAME
