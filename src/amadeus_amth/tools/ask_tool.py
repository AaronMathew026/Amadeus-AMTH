"""ask_user: put a question to the user with a few answers to tap.

In a live chat the agent loop (agent.py) intercepts this call: the question
becomes the reply, the options are shown as buttons under it, and the turn
ends there. The user's pick arrives as their next message. So the function
below only ever runs where nobody can answer: a heartbeat or a routine.
"""

ANSWER_WAITING = (
    "The question is on the user's screen with buttons for the options. Their "
    "answer will arrive as their next message."
)

MAX_OPTIONS = 6


def clean_options(options) -> list[str]:
    """The options as short, distinct strings; at most MAX_OPTIONS."""
    if isinstance(options, str):
        options = [o for o in options.replace("|", "\n").splitlines()]
    seen, out = set(), []
    for option in options or []:
        text = " ".join(str(option).split())[:80]
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)
    return out[:MAX_OPTIONS]


def ask_user(question: str, options: list | None = None) -> str:
    return (
        "Error: ask_user only works while the user is chatting with you. Nobody "
        "is here to answer right now; use send_message if it can't wait."
    )


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": (
                "Ask the user to choose before you go on, when you genuinely need "
                "their decision and there are a few concrete answers (which of two "
                "files, approve a plan, morning or evening). They get buttons. "
                "Your turn ends here; their pick comes back as their next message. "
                "Not for open questions or small talk: just ask those in your reply."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "question": {"type": "string", "description": "The question, as you'd say it."},
                    "options": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": f"2 to {MAX_OPTIONS} short answers they can tap.",
                    },
                },
                "required": ["question", "options"],
            },
        },
    }
]

FUNCTIONS = {"ask_user": ask_user}
