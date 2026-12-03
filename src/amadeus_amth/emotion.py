"""Emotion classifier for the sidebar lights (the animated face).

The UI asks for this *after* a reply is already on screen, so the extra beam
call never delays the answer. Any failure falls back to the default face.
"""

import ollama
from fastapi import APIRouter
from pydantic import BaseModel

# The agent's own faces, each with a hint so the model knows when it fits.
# The other expressions explain themselves.
AGENT_EMOTIONS = {
    "Confident": "an ordinary answer, the calm default",
    "Focused": "careful technical or step-by-step work",
    "Thinking": "weighing options, planning, or not being sure yet",
    "Powered Up": "a big task finished or a clear win",
    "Alert": "a warning, an error, a risk, or something that needs the user now",
}
# Must match the EMOTIONS names in web/lights.js.
EMOTIONS = list(AGENT_EMOTIONS) + [
    "Happy", "Overjoyed", "Smiling", "Pouting", "Sad", "Crying", "Angry",
    "Surprised", "Embarrassed", "Sleepy", "In Love", "Winking", "Confused",
    "Cool", "Dizzy", "Hug",
]
DEFAULT_EMOTION = "Confident"
MAX_CHARS = 1500

PROMPT = (
    "You pick the facial expression a capable AI agent would make while saying "
    "the message it is given. Choose exactly one from this list: "
    + ", ".join(EMOTIONS)
    + ". The agent's own faces fit these moments: "
    + "; ".join(f"{name} for {hint}" for name, hint in AGENT_EMOTIONS.items())
    + ". Reply with the name only, nothing else."
)


def match(answer: str) -> str:
    """The emotion named in the model's answer, or the default."""
    answer = answer.strip().lower()
    squashed = answer.replace(" ", "")
    # Longest names first so "overjoyed" is not mistaken for a shorter match;
    # "poweredup" or "inlove" without the space still count.
    for name in sorted(EMOTIONS, key=len, reverse=True):
        if name.lower() in answer or name.lower().replace(" ", "") in squashed:
            return name
    return DEFAULT_EMOTION

client = ollama.AsyncClient()
router = APIRouter()


class EmotionRequest(BaseModel):
    text: str


async def classify(text: str) -> str:
    try:
        # Picking one name off a list needs little reasoning: on "low" beam
        # chose the same face as on its default effort in every test, in
        # half the time (1.7 s against 3.5 s on average).
        response = await client.chat(
            model="beam:cloud",
            think="low",
            messages=[
                {"role": "system", "content": PROMPT},
                {"role": "user", "content": text[:MAX_CHARS]},
            ],
        )
        answer = response.message.content or ""
    except Exception as e:
        print(f"[emotion] Classification failed: {e!r}")
        return DEFAULT_EMOTION
    return match(answer)


@router.post("/emotion")
async def emotion(request: EmotionRequest):
    return {"emotion": await classify(request.text)}
