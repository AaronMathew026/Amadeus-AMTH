"""Reading the JSON a model was asked for.

Sleep-time consolidation, the heartbeat's triage and the DeepThink judge all
ask for JSON (Ollama's `format` schema). Not every model honours that: glm on
Ollama's cloud wraps the object in a ```json fence, and a thinking model can
leave a <think> block in front of it. json.loads on the raw text failed on
both, so consolidation threw away whole passes ("Unreadable consolidation")
and a triage that couldn't be read ran the beat in full.
"""

import json
import re

_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n?(.*?)\n?\s*```$", re.DOTALL)


def parse_json(text) -> dict | None:
    """The JSON object in a model's reply, or None if there isn't one."""
    if not isinstance(text, str):
        return None
    text = text.rsplit("</think>", 1)[-1].strip()
    fenced = _FENCE.match(text)
    if fenced:
        text = fenced[1].strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        # Prose around the object ("Here you go: {...}"): take the outermost braces.
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            value = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None
