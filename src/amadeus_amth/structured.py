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


def _closed(text: str) -> str:
    """A cut-off object closed again. glm on Ollama's cloud now and then stops
    one character short: '{"act": true, "reason": "deadline tonight"' — the
    triage verdict was read as unreadable and its answer lost."""
    closers, in_string, escaped = [], False, False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            closers.append("}" if ch == "{" else "]")
        elif ch in "}]" and closers:
            closers.pop()
    return text + ('"' if in_string else "") + "".join(reversed(closers))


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
        start, end = text.find("{"), text.rfind("}")
        if start < 0:
            return None
        candidates = []
        if end > start:
            # Prose around the object ("Here you go: {...}"): the outermost braces.
            candidates.append(text[start:end + 1])
        # An object cut off before its closing brace.
        candidates.append(_closed(text[start:]))
        for candidate in candidates:
            try:
                value = json.loads(candidate)
                break
            except json.JSONDecodeError:
                continue
        else:
            return None
    return value if isinstance(value, dict) else None
