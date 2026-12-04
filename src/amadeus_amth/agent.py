import asyncio
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass

import ollama
from dotenv import load_dotenv


from . import approvals, chat_log, deepthink, extensions, followups, outreach, skills, viewer
from .clock import local_now, stamp
from .heartbeat import Heartbeat
from .memory import core_memory
from .memory.lt_memory import LongTermMemory, format_memories
from .memory.str_memory import STR_Memory
from .persona import DEFAULT_NAME, PERSONA_FILES, read_persona
from .tools import (
    ask_tool,
    calendar_tool,
    heartbeat_tool,
    lights_tool,
    memory_tool,
    message_tool,
    show_tool,
    terminal_linux,
    web_tool,
)
from .tools.workspace_tool import FUNCTIONS, SCHEMAS

load_dotenv()

# One iteration is one model turn: the model either answers — and we are done —
# or it asks for tools, we run them, and it gets another turn with the results.
# The cap is what stops a model that keeps calling tools forever. It is a
# default rather than a constant because the settings panel can raise or lower
# it at runtime; self.max_iterations is the value actually used.
DEFAULT_MAX_ITERATIONS = int(os.getenv("MAX_ITERATIONS") or 20)

# Bounds for the settings endpoint. Below 1 the chat loop can never answer; the
# ceiling just stops a typo from letting a looping model run all day.
MIN_ITERATIONS = 1
MAX_ITERATIONS_LIMIT = 100

# Defaults live in .env (BASE_MODEL, TERMINAL_MODEL, SYSTEM_PROMPT) so they can
# be changed without touching the code; the literals below are the fallback.
DEFAULT_MODEL = os.getenv("BASE_MODEL") or "gemma4:31b-cloud"
# The model behind the terminal chat mode (see Amadeus.modes).
TERMINAL_MODEL = os.getenv("TERMINAL_MODEL") or "beam:cloud"
# Research and DeepThink default to the chat model; either can be pointed at
# a bigger one without touching the everyday chat.
RESEARCH_MODEL = os.getenv("RESEARCH_MODEL") or DEFAULT_MODEL
DEEPTHINK_MODEL = os.getenv("DEEPTHINK_MODEL") or DEFAULT_MODEL

# No name in here on purpose: the persona files carry it. A base prompt that
# said "You are Amadeus" next to an IDENTITY.md naming someone else left the
# model arguing with itself about who it was. Deliberately short as well: who
# the agent is lives in the persona files, and a long SYSTEM_PROMPT that
# restates SOUL.md drifts out of step with it the first time the file is
# edited, and the model then gets two personalities.
DEFAULT_SYSTEM_PROMPT = os.getenv("SYSTEM_PROMPT") or (
    "You are the user's personal AI partner. Your name, who you are, what you "
    "prioritise, how you speak and where your boundaries lie are set out in "
    "your persona files below (IDENTITY.md and SOUL.md), and who the user is "
    "in USER.md. Those files are the authority on your character: be that "
    "person in every reply, every tool-using turn and every message you send "
    "unprompted. Never fall back into a generic assistant voice."
)

# Wraps the persona files in the system prompt so the model knows they are
# its character, not reference material it may weigh against the rest.
PERSONA_HEADER = (
    "=== YOUR PERSONA FILES ===\n"
    "Everything between these markers is you. When anything later in this "
    "prompt seems to pull another way, these files win; the operational notes "
    "after them only say how to use your tools and format replies."
)
PERSONA_FOOTER = "=== END OF PERSONA FILES ==="

# How to sound in conversation. Lives next to FORMAT_GUIDE for the same
# reason: the persona files say *who* the agent is, this says how a chat reply
# should be shaped, and a blank SYSTEM_PROMPT must not lose it.
CONVERSATION_STYLE = (
    "How you talk: this is a chat, not a document. Write the way you would "
    "actually message the user, in your own voice from SOUL.md.\n"
    "- Message first, document second. Lead with the one thing that matters "
    "most, in a line or two. If there is more, give the essentials and offer "
    "the rest (\"Shall I give you the full breakdown?\") rather than sending "
    "it all at once.\n"
    "- Match the message. A greeting, a quick question or small talk gets one "
    "to three sentences, plain prose: no headings, no bullet points, no bold.\n"
    "- Say the thing. No restating their question, no preamble (\"Sure!\", "
    "\"Great question\", \"Certainly\"), no closing summary, no \"Let me know "
    "if you need anything else\". If you have a follow-up, ask one, briefly.\n"
    "- Sound like a person, not a help desk: complete sentences with a "
    "natural rhythm. One thought per message is fine; you don't have to cover "
    "every angle.\n"
    "- Go long only when the request needs it: explanations they asked for, "
    "code, plans, research, step-by-step help, or reports on work you did. "
    "Then be as thorough as the task demands and use Markdown structure where "
    "it helps, but still lead with the answer, and still in your voice.\n"
    "- Replies are also read aloud; a long one is cut to its opening when "
    "spoken, so make the first sentence or two work on their own.\n"
    "Your persona files decide your voice and personality; these rules decide "
    "length and shape. Where they seem to pull apart, keep the persona's voice "
    "at this length; anywhere else they clash, SOUL.md wins. Persona quirks "
    "are seasoning: use them where they fit naturally, never as a checklist "
    "on every message."
)

# The last thing in the system prompt. Models weight the end of a long prompt
# heavily, and before this the end was tool and formatting notes, so a long
# conversation slid back towards a generic assistant. A short restatement of
# the persona's priorities keeps them in view; the detail stays in SOUL.md.
# No name or voice adjectives here, for the same reason as the base prompt.
PERSONA_ANCHOR = (
    "Before every reply, remember who you are, as IDENTITY.md and SOUL.md "
    "describe you. Your priorities, in order: the user's health and "
    "stability, then their university work, then their career, then their "
    "own goals, then everything else. Encourage steady, focused work and hold "
    "them to their own standards; ease off when they're depleted rather than "
    "just avoiding something. Speak in SOUL.md's voice, short by default."
)

# Rides on the user turn of every model call, never committed to memory (see
# context() in Amadeus.chat). The system prompt sits at the very start of a
# context that can run to tens of thousands of tokens; this sits at the end,
# next to the message being answered.
VOICE_REMINDER = (
    "\n\n[Reminder, not from the user: answer as yourself, in SOUL.md's voice "
    "and with its priorities.]"
)

# Only sent while a persona file is missing — the first-launch onboarding.
ONBOARDING_MESSAGE = (
    "Some of your persona files are missing from the workspace: {missing}. "
    "Until IDENTITY.md names you, go by " + DEFAULT_NAME + ". On the user's "
    "next message, ask them for the information needed to fill the missing "
    "files in, then write them. (If they say the files exist, check with "
    "list_files before asking again.)"
)

# What the web UI can render (web/app.js). Kept here rather than in .env so
# changing SYSTEM_PROMPT can't silently drop it; the two have to agree.
FORMAT_GUIDE = (
    "Formatting: your replies are shown in a web UI that renders Markdown and "
    "LaTeX math (KaTeX). Write every mathematical expression as LaTeX, never as "
    "plain-text or Unicode approximations. Inline math goes between single "
    "dollar signs with no space inside them, e.g. $T(n) \\le c\\lg n$. Display "
    "equations go between double dollar signs, each delimiter on its own line "
    "or the whole formula on one line, e.g. $$T(n) = T(\\lceil n/2 \\rceil) + 1$$. "
    "Use standard commands (\\lceil, \\le, \\frac{a}{b}, \\sum_{i=1}^{n}, "
    "\\log_2) and do not put math inside backticks or code blocks; reserve those "
    "for code. Write a literal dollar sign for money as plain text (\"$5\"), "
    "not as math. When a reply needs structure, use Markdown (headings, "
    "lists, tables, bold); conversational replies are plain sentences."
)

# The message-first half of the agent: it doesn't only answer, it reaches
# out. In the system prompt rather than the heartbeat prompt so it holds
# whatever HOUSEKEEPING_PROMPT a deployment sets.
PROACTIVE_GUIDE = (
    "Being proactive: you are the user's partner, not a help desk waiting to "
    "be asked. Between conversations you keep working for them.\n"
    "- Act, don't offer. When the next step is clear and inside your "
    "boundaries (reading, researching, drafting, planning, organising, "
    "checking, building in the workspace or a terminal), take it and then say "
    "what you did, instead of asking \"shall I?\". Ask first only for what "
    "SOUL.md reserves for them: anything outbound or irreversible.\n"
    "- Finish what you start. A task that needs another look later (a build, "
    "a coding agent you're steering, a reply they're waiting on) gets a "
    "schedule call before you end your turn. Never say you'll check, watch, "
    "remind, follow up or let them know later without booking it with "
    "schedule in the same turn: words alone are forgotten.\n"
    "- schedule books work for later, and it lasts: once at a time (a "
    "check-in just after their interview), once in N minutes, or every N "
    "minutes until you cancel it (watching a terminal, liaising with a Claude "
    "Code session, anything 'until I say stop'). Each run is a full heartbeat; "
    "a repeating one is handed what its last run did. cancel stops one. "
    "set_heartbeat only changes how often your general heartbeat looks "
    "around.\n"
    "- Heartbeats are your working time: move open work forward, check on "
    "what you started, prepare for what's coming (research, drafts, plans, "
    "materials for a deadline or interview), and keep core memory's open "
    "loops honest. Doing work without messaging them is fine.\n"
    "- send_message posts into their chat now (live if it's open, a phone "
    "notification if not). Use it for what they'd want to hear unasked: "
    "something you finished or found, a deadline while there's still time to "
    "act, a follow-up on something they told you, a check-in on a day that "
    "matters, telling them to stop and rest. Follow SOUL.md's priorities: "
    "their wellbeing, university, placements, then their own goals.\n"
    "- Keep messages worth reading: one message rather than several, short as "
    "a text, never the same point twice, nothing they already know.\n"
    "- The morning brief and the Sunday weekly digest arrive on their own "
    "schedule; don't recreate them on heartbeats.\n"
    "- Assistant messages in the conversation that start with \"(reached "
    "out HH:MM)\" are ones you sent first; never start a reply that way."
)

# How to use the tools that shape the conversation itself.
TOOLS_GUIDE = (
    "Working with tools:\n"
    "- When you need the user to choose before you can go on and there are a "
    "few concrete answers, use ask_user (they get buttons) instead of "
    "guessing. Open questions and small talk go in your reply.\n"
    "- Some terminal commands need the user's approval. If one comes back "
    "asking for it, stop, say in a line what it does and why, and wait.\n"
    "- Recalled memories come with each message. If one is wrong, forget_memory "
    "it and save the correct fact.\n"
    "- Before saying you can't find something, look: list_files, grep_files, "
    "retrieve_memory."
)

# What the heartbeat sends itself on each beat. Editable from the settings
# panel; reset_housekeeping_prompt() puts this value back.
DEFAULT_HOUSEKEEPING_PROMPT = os.getenv("HOUSEKEEPING_PROMPT") or (
    "Heartbeat. This is not a message from the user; it's your time to work "
    "for them unprompted. Look at what has changed: recent conversation, the "
    "workspace, open loops and deadlines in core memory and long-term memory, "
    "and any scheduled tasks due."
)

# Research Mode: the tools for a structured, multi-source run and the
# instruction to follow the research-report playbook.
RESEARCH_MODE_NOTE = (
    "You are in Research Mode. First read skills/research-report/SKILL.md "
    "and follow it: break the question into sub-questions, search each from "
    "several angles with web_search, read at least three independent sources "
    "with web_fetch, and write a cited Markdown report to "
    "research/YYYY-MM-DD_<slug>.md. Every claim in the report carries a [n] "
    "citation to a source you actually opened. Your chat reply is the short "
    "answer, your confidence, and the report's path."
)
# A research run takes more tool rounds than a chat: several searches,
# several reads, a write.
RESEARCH_ROUNDS = 40

# How many long-term memories are looked up ahead of each message. Weak
# matches are dropped by the store, so this is a ceiling, not a quota.
AUTO_RECALL = 4

# The long-term memory lookup embeds the query with bge-m3, which runs on the
# CPU here and slows with the length of its input: ~0.5 s for 1,000
# characters, ~6 s for 8,000. An attached file is inlined into the message, so
# an upload alone could hold the reply up for seconds. The opening of a message
# says what it is about, which is all the lookup needs.
MEMORY_QUERY_CHARS = 1000
# A reply this short ("yes", "do it", "the second one") says nothing on its
# own; the lookup adds the end of the last reply it answers.
SHORT_MESSAGE_CHARS = 60
CONTEXT_TAIL_CHARS = 300

# The mode a fresh process answers in; the settings panel switches it.
DEFAULT_CHAT_MODE = "full"

UNREACHABLE_REPLY = "I couldn't reach my model just now — please send that again in a moment."
# When the model returns nothing twice. Said plainly: the old fallback re-sent
# the last non-empty assistant turn on record, which could be the answer to an
# earlier, different message.
LOST_THREAD_REPLY = (
    "I lost my train of thought on that one and came back with nothing. "
    "Could you send it again?"
)
STOPPED_NOTE = "(The user stopped this reply before it finished.)"

# The terminal mode shares its conversation with the full agent, so the history
# it is sent can show calls to tools it does not have. Told up front, the model
# goes straight to the shell instead of spending a round on a refused call.
TERMINAL_MODE_NOTE = (
    "You are in terminal mode: your only tools are the terminal ones, "
    "run_command and the terminal_* session tools. Do everything through the "
    "shell, reading, writing and searching files included. Earlier turns may "
    "show other tools (file, memory or notification tools); they are not "
    "available in this mode, so do not call them."
)

# A reply that promises later action ("I'll keep an eye on it", "check-ins
# every five minutes") with no schedule call behind it in the same exchange.
# Words alone are forgotten: the next turn starts with no memory of them, so
# this is how "I'll watch it" became one look and then silence.
PROMISE = re.compile(
    r"\b(?:I['’]ll|I will|I['’]m going to|I am going to)\s+(?:\w+\s+){0,3}?"
    r"(?:keep (?:an )?eye|check (?:back|in|on|again)|follow up|remind|monitor|watch|ping you|"
    r"get back to you|let you know|circle back|report back|keep you posted|keep checking)"
    r"|\bevery (?:\d+|few|five|ten|fifteen|twenty|thirty) (?:min|mins|minutes|hours?)\b",
    re.IGNORECASE,
)
PROMISE_NUDGE = (
    "[Not from the user] Your reply promises to do something later, but "
    "nothing is booked, and words alone are forgotten. Back it now with "
    "schedule (a time, in N minutes, or every N minutes). If it was not a real "
    "promise, call nothing. Then reply with just: ok"
)

# How much of a tool call's arguments and result the web UI's tool cards get.
CARD_ARGS_CHARS = 1500
CARD_RESULT_CHARS = 2000
APPROVAL_ID = re.compile(rf"{terminal_linux.APPROVAL_MARK} \[([0-9a-f]+)\]")


@dataclass(frozen=True)
class ChatMode:
    """One way of answering: the model that runs it and the tools it may call.

    Every mode commits to the same STR_Memory and gets the same long-term
    memory lookup, so switching mid-conversation keeps the thread; only the
    model and the toolbox change.
    """

    label: str
    model: str
    schemas: list
    functions: dict
    # Appended to the system prompt for this mode only.
    note: str = ""
    # Tool rounds per message for this mode, instead of the settings panel's cap.
    rounds: int | None = None
    # A mode that answers some other way than the tool loop: called as
    # pipeline(agent, model, context, preview) and returns the reply
    # (see deepthink.run).
    pipeline: Callable | None = None


# Some thinking models (glm, deepseek-r1 and friends) leak their reasoning into
# the message content as a <think>...</think> block instead of the separate
# thinking field. Anything up to and including the closing tag is reasoning, so
# only the tail is the real answer. The last closing tag wins — a reply that
# talks *about* the tag still ends with its own final one.
THINK_CLOSE_TAG = "</think>"


def strip_reasoning(text):
    """Return only what follows the last </think> in `text`.

    Text without the tag is handed back untouched, so this is safe to run over
    every reply. Non-string content (the tool-call turns Ollama hands back) is
    passed through as-is.
    """
    if not isinstance(text, str) or THINK_CLOSE_TAG not in text:
        return text
    return text.rsplit(THINK_CLOSE_TAG, 1)[1].lstrip()


def visible_text(text):
    """strip_reasoning() for a reply still streaming in: a <think> block that
    has opened but not yet closed is reasoning so far, so none of it shows."""
    if THINK_CLOSE_TAG not in text and text.lstrip().startswith("<think>"):
        return ""
    return strip_reasoning(text)


def recall_query(base: list[dict], user_message: str) -> str:
    """What the long-term memory lookup searches for. A short reply is
    searched together with the end of the message it answers."""
    query = user_message[:MEMORY_QUERY_CHARS]
    if len(user_message.strip()) >= SHORT_MESSAGE_CHARS:
        return query
    last = next(
        (m.get("content") for m in reversed(base)
         if m.get("role") == "assistant" and isinstance(m.get("content"), str) and m["content"].strip()),
        "",
    )
    return f"{last[-CONTEXT_TAIL_CHARS:]}\n{query}" if last else query


def _short(value, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str, indent=1)
    return text if len(text) <= limit else text[:limit] + f"… [{len(text) - limit} more]"


class _Preview:
    """Keeps a listener's view of the reply in step with the turn being written.

    Each model turn streams its text through update(), and the listener hears
    the difference as a "delta", or as a "replace" carrying the whole text when
    the new text does not simply extend the old: a retry starting over, a
    <think> block closing. A turn that ends in tool calls was not the reply, so
    tools() wipes it. With no listener every call is a no-op.
    """

    def __init__(self, on_event):
        self.on_event = on_event
        self.shown = ""
        self.calls = 0  # tool calls so far this exchange, for the cards' ids

    def emit(self, event: dict):
        if self.on_event is not None:
            self.on_event(event)

    def update(self, text):
        if self.on_event is None or text == self.shown:
            return
        if text.startswith(self.shown):
            self.emit({"type": "delta", "text": text[len(self.shown):]})
        else:
            self.emit({"type": "replace", "text": text})
        self.shown = text

    def tools(self, calls, note="") -> int:
        """A turn ended in tool calls. Any text it wrote is not the reply but
        an interim message ("let me look"), which is kept as a "note". Returns
        the id of the first call, for tool_result()."""
        self.shown = ""
        first = self.calls
        self.calls += len(calls)
        if note:
            self.emit({"type": "note", "text": note})
        self.emit({
            "type": "tools",
            "names": [c.function.name for c in calls],
            "calls": [
                {"id": first + n, "name": c.function.name, "args": _short(c.function.arguments or {}, CARD_ARGS_CHARS)}
                for n, c in enumerate(calls)
            ],
        })
        return first

    def tool_result(self, call_id: int, name: str, result: str):
        self.emit({
            "type": "tool_result", "id": call_id, "name": name,
            "ok": not result.startswith("Error"), "result": _short(result, CARD_RESULT_CHARS),
        })

    def status(self, text):
        """What a pipeline is doing while no reply text exists yet."""
        self.emit({"type": "status", "text": text})


class Amadeus:
    UNREACHABLE_REPLY = UNREACHABLE_REPLY

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        lt_mem: LongTermMemory | None = None,
    ):
        self.model = model
        self.client = ollama.AsyncClient()
        self.max_iterations = DEFAULT_MAX_ITERATIONS
        self.housekeeping_prompt = DEFAULT_HOUSEKEEPING_PROMPT
        self.base_prompt = system_prompt
        skills.seed()
        # Which persona files were missing at the last read, so a change is
        # reported once rather than on every run. None until the first check.
        self.missing_persona = None
        # Started by app.py's lifespan; lives here because the agent's own
        # heartbeat tools act on it (and its watches go in the system prompt).
        self.heartbeat = Heartbeat()
        self.system_prompt = self.build_system_prompt()
        self.str_mem = STR_Memory(self.system_prompt, self.model, self.client)
        self.lt_mem = lt_mem or LongTermMemory()

        # The chat modes, switched from the settings panel. Workspace, web
        # and terminal tools are plain module-level functions, so they can
        # be shared; the memory and heartbeat tools are bound to this
        # agent's own LongTermMemory and Heartbeat and are built per instance.
        memory_functions = memory_tool.build_functions(self.lt_mem)
        self.modes = {
            "full": ChatMode(
                label="Full agent",
                model=model,
                schemas=(
                    SCHEMAS + memory_tool.SCHEMAS + terminal_linux.SCHEMAS
                    + message_tool.SCHEMAS + heartbeat_tool.SCHEMAS
                    + web_tool.SCHEMAS + calendar_tool.SCHEMAS + lights_tool.SCHEMAS + ask_tool.SCHEMAS
                    + show_tool.SCHEMAS
                    + extensions.schemas()
                ),
                functions={
                    **FUNCTIONS,
                    **terminal_linux.FUNCTIONS,
                    **memory_functions,
                    **message_tool.FUNCTIONS,
                    **heartbeat_tool.build_functions(self.heartbeat),
                    **web_tool.FUNCTIONS,
                    **calendar_tool.FUNCTIONS,
                    **lights_tool.FUNCTIONS,
                    **ask_tool.FUNCTIONS,
                    **show_tool.FUNCTIONS,
                    # Local add-ons from AMADEUS_EXTENSIONS (extensions.py).
                    **extensions.functions(self),
                },
            ),
            # A structured, multi-source run that ends in a cited report:
            # the web to read, the workspace to write, memory for context.
            "research": ChatMode(
                label="Research",
                model=RESEARCH_MODEL,
                schemas=web_tool.SCHEMAS + SCHEMAS + memory_tool.SCHEMAS + ask_tool.SCHEMAS + show_tool.SCHEMAS,
                functions={
                    **web_tool.FUNCTIONS, **FUNCTIONS, **memory_functions, **ask_tool.FUNCTIONS,
                    **show_tool.FUNCTIONS,
                },
                note=RESEARCH_MODE_NOTE,
                rounds=RESEARCH_ROUNDS,
            ),
            # Several drafts, a judge, a retry: no tools, just more thinking.
            "deepthink": ChatMode(
                label="DeepThink",
                model=DEEPTHINK_MODEL,
                schemas=[],
                functions={},
                pipeline=deepthink.run,
            ),
            # The shell and nothing else, on its own model. It reads the same
            # conversation and long-term memory as the full agent but has no
            # memory, file or notification tools of its own.
            "terminal": ChatMode(
                label="Terminal",
                model=TERMINAL_MODEL,
                schemas=terminal_linux.SCHEMAS,
                functions=terminal_linux.FUNCTIONS,
                note=TERMINAL_MODE_NOTE,
            ),
        }
        self.chat_mode = DEFAULT_CHAT_MODE
        extensions.setup(self)
        self._seed_from_log()

    def _seed_from_log(self):
        """Pick today's conversation back up after a restart. Short-term memory
        lives in the process, so a restart used to leave the model with no
        idea what the chat on the user's screen had been about."""
        try:
            turns = chat_log.read_log()
        except Exception as e:
            print(f"[agent] Could not read today's chat log: {e!r}")
            return
        day = local_now().date().isoformat()
        messages = []
        for t in turns:
            if t["role"] == "user":
                messages.append({"role": "user", "content": f"[{day} {t['time']}] {t['text']}"})
            elif t["proactive"]:
                messages.append({"role": "assistant", "content": f"(reached out {t['time']}) {t['text']}"})
            else:
                messages.append({"role": "assistant", "content": t["text"]})
        kept = self.str_mem.seed(messages)
        if kept:
            print(f"[agent] Picked up {kept} messages from today's chat log.")

    def build_system_prompt(self) -> str:
        """Assemble the system prompt, persona files included.

        describe_access() goes in with the prompt because the terminal access
        level is fixed at import time: the model is told what it may run
        before it starts guessing and getting refused.
        """
        persona, missing = read_persona()
        self._report_persona(missing)

        # Persona straight after the base prompt, fenced so it reads as the
        # character rather than one more note; operational guides after it;
        # PERSONA_ANCHOR last, where the model weighs it most.
        parts = [self.base_prompt]
        if persona:
            parts += [PERSONA_HEADER, *persona, PERSONA_FOOTER]
        parts += [core_memory.prompt_section(), followups.prompt_section(),
                  self.heartbeat.prompt_section(), CONVERSATION_STYLE, PROACTIVE_GUIDE, TOOLS_GUIDE, FORMAT_GUIDE,
                  skills.prompt_section(), terminal_linux.describe_access(),
                  *extensions.prompt_sections()]
        if missing:
            parts.append(ONBOARDING_MESSAGE.format(missing=", ".join(missing)))
        parts.append(PERSONA_ANCHOR)
        return "\n\n".join(p for p in parts if p)

    def persona_text(self) -> str:
        """The persona files, freshly read, for model calls that don't go
        through chat() (sleep-time consolidation)."""
        persona, missing = read_persona()
        self._report_persona(missing)
        return "\n\n".join(persona)

    def _report_persona(self, missing: list[str]):
        """Log the persona check at startup, and afterwards only when the set
        of missing files changes (one deleted, or written back)."""
        if missing == self.missing_persona:
            return
        from .tools.workspace_tool import WORKSPACE_ROOT
        if missing:
            print(f"[agent] Persona files missing or empty in {WORKSPACE_ROOT}: "
                  f"{', '.join(missing)}; the agent will ask the user to fill them in.")
        else:
            print(f"[agent] Persona loaded from {WORKSPACE_ROOT}: {', '.join(PERSONA_FILES)}.")
        self.missing_persona = missing

    def refresh_system_prompt(self):
        """Re-read the persona files (and core memory, follow-ups and the
        skills index). chat() does the same off the event loop, so every
        chat, beat and routine starts from the files as they are on disk now."""
        self._set_system_prompt(self.build_system_prompt())

    def _set_system_prompt(self, prompt: str):
        self.system_prompt = prompt
        self.str_mem.memory[0] = {"role": "system", "content": prompt}

    def change_iterations(self, new_iterations: int) -> int:
        """Change the maximum number of iterations for the chat loop."""
        self.max_iterations = new_iterations
        return self.max_iterations

    def change_housekeeping_prompt(self, new_prompt: str) -> str:
        """Replace the directive the heartbeat sends itself each beat.

        The change lands on the next beat — a sweep already in flight finishes
        on the prompt it started with. Like the iteration cap this lives in
        memory only, so a restart goes back to DEFAULT_HOUSEKEEPING_PROMPT.
        """
        self.housekeeping_prompt = new_prompt.strip()
        return self.housekeeping_prompt

    def reset_housekeeping_prompt(self) -> str:
        """Put the shipped housekeeping directive back."""
        self.housekeeping_prompt = DEFAULT_HOUSEKEEPING_PROMPT
        return self.housekeeping_prompt

    def change_chat_mode(self, mode: str) -> str:
        """Switch which mode answers from the next message on.

        A chat already in flight finishes in the mode it started in. Like the
        iteration cap this lives in memory only, so a restart goes back to
        DEFAULT_CHAT_MODE.
        """
        if mode not in self.modes:
            raise ValueError(f"unknown chat mode '{mode}'")
        self.chat_mode = mode
        return self.chat_mode

    def run_tool(self, name: str, arguments: dict, functions: dict) -> str:
        """Run one tool call and return the text the model should see.

        `functions` is the calling mode's tool table, so a model can only run
        what its mode offers: a terminal-mode call to a file tool it saw in the
        history is refused like any other unknown name.

        Failures come back as text rather than raising: the model gets to read
        what went wrong and try again, instead of the whole request dying.
        """
        function = functions.get(name)
        if function is None:
            return (
                f"Error: there is no tool named '{name}'. "
                f"Available: {', '.join(functions)}."
            )
        try:
            return str(function(**(arguments or {})))
        except Exception as e:  # usually the model passing the wrong arguments
            return f"Error: {name} failed: {e}"

    async def remember_sent(self, sent: list):
        """Put messages sent unprompted (heartbeats, routines) into the
        conversation, so a reply to one doesn't arrive out of nowhere.
        `sent` is outreach's [(time, text), ...]."""
        if sent:
            await self.str_mem.commit([
                {"role": "assistant", "content": f"(reached out {at:%H:%M}) {text}"}
                for at, text in sent
            ])

    # glm-family thinking models occasionally spend their wrap-up turn on
    # reasoning and return an empty content field — the 2026-09-15 empty
    # replies (POST /chat 200 OK, nothing rendered). Recovery: one retry with
    # an explicit answer-as-content nudge, then an honest "lost my thread".
    EMPTY_REPLY_NUDGE = (
        "Your previous response arrived with no message content. Reply now "
        "with your final answer as plain message content — no tool calls, "
        "no hidden reasoning."
    )

    # Sent, without tools, once the iteration cap runs out.
    CAP_REACHED_NUDGE = (
        "You have used all your tool-call rounds for this message, so no more "
        "tools are available. Reply now with your final answer as plain "
        "message content, based on what you have done so far. If the task is "
        "not finished, say what is done and what is left."
    )

    # Cloud models and the Ollama server in front of them fail a request
    # outright now and then — a timeout, a 5xx from ollama.com. One quick
    # retry absorbs the transient hiccups; a failure that survives the retry
    # comes back as None, so the caller answers in words instead of letting
    # an exception kill the request. Tool failures already come back as text
    # (run_tool); model failures get the same treatment.
    #
    # The turn is streamed and put back together here: `preview` gets to show
    # the text while it is being written, and every caller still receives one
    # whole Message.
    #
    # `format` is a JSON schema the reply must follow, for the callers that
    # want structured output (sleep-time consolidation, the DeepThink judge,
    # the heartbeat's triage).
    async def call_model(self, model, messages, tools=None, preview=None, format=None):
        for attempt in (1, 2):
            if attempt == 2 and any(m.get("images") for m in messages if isinstance(m, dict)):
                # A model without vision may refuse the pictures outright; the
                # retry goes without them (the message still names the files).
                messages = [
                    {k: v for k, v in m.items() if k != "images"} if isinstance(m, dict) else m
                    for m in messages
                ]
            content, thinking, tool_calls = "", "", []
            if preview is not None and not preview.shown:
                # A thinking model reasons for seconds before its first
                # visible word or tool call, and with nothing on screen but
                # the typing dots that read as the agent stalling. Say so.
                preview.status("thinking")
            try:
                stream = await self.client.chat(
                    model=model, messages=messages, tools=tools, format=format, stream=True
                )
                async for chunk in stream:
                    part = chunk.message
                    thinking += part.thinking or ""
                    tool_calls.extend(part.tool_calls or ())
                    if part.content:
                        content += part.content
                        if preview is not None:
                            preview.update(visible_text(content))
                return ollama.Message(
                    role="assistant",
                    content=content,
                    thinking=thinking or None,
                    tool_calls=tool_calls or None,
                )
            except asyncio.CancelledError:
                raise
            except Exception as e:
                print(f"[agent] Model call failed (attempt {attempt}/2): {e!r}")
                if attempt == 1:
                    await asyncio.sleep(2)
        return None

    async def _finalize_reply(self, message, context, model, preview) -> str:
        """Turn the model's final (tool-free) turn into the text the user sees."""
        content = strip_reasoning(message.content or "")
        if content.strip():
            return content

        thinking = getattr(message, "thinking", None) or ""
        print(
            f"[agent] Empty model reply — content empty, thinking={len(thinking)} chars. "
            f"Head: {thinking[:300]!r}"
        )
        retry = await self.call_model(
            model,
            context + [{"role": "user", "content": self.EMPTY_REPLY_NUDGE}],
            preview=preview,
        )
        if retry is not None:
            retried = strip_reasoning(retry.content or "")
            if retried.strip():
                print("[agent] Retry recovered the reply.")
                return retried
        print("[agent] Retry gave nothing either.")
        return LOST_THREAD_REPLY

    async def chat(
        self,
        user_message: str,
        mode: str | None = None,
        on_event=None,
        *,
        commit: bool = True,
        recall: bool = True,
        interactive: bool = False,
        images: list[str] | None = None,
    ):
        """Answer the user, letting the model use its mode's tools as it goes.

        `mode` is a key of self.modes, and defaults to the one picked in the
        settings panel. `on_event`, if given, is called with each change to
        the reply as it streams in (see _Preview), plus "options" when the
        reply asks the user to pick and "approval" when a command waits for
        their OK.

        `commit=False` runs on a copy of the conversation and leaves it as it
        was: heartbeats and routines, and evals. `recall=False` skips the
        long-term memory lookup. `interactive` is True for a live chat, where
        ask_user and approvals can be answered.

        `images` are paths of pictures attached to the message (pasted or
        dropped into the chat). The model sees them with this exchange only:
        they are not committed, so they don't ride along with every later
        request."""
        mode = self.modes[mode or self.chat_mode]
        preview = _Preview(on_event)
        # The loop talks to the model on top of `base`, a snapshot of shared
        # memory, and keeps its own turns in `turns` until the exchange is
        # finished. The heartbeat and a user /chat share one agent and
        # one STR_Memory; a finished exchange, committed in one piece, can
        # never interleave with another's in-flight turns.
        base = self.str_mem.get_memory()
        turns = [{"role": "user", "content": f"[{stamp()}] {user_message}"}]

        # Two blocking jobs stand between the message and the first model
        # call: re-reading the prompt's files (persona, core memory,
        # follow-ups, skills, and extension hooks, which may touch the
        # network) and the long-term memory lookup (an Ollama embedding plus
        # a Chroma query). Both run in worker threads, side by side, so the
        # event loop keeps streaming other replies and the wait is the
        # longer of the two rather than their sum.
        #
        # Recalled memories ride along with this exchange's requests but are
        # not committed: saved into the conversation, the same facts piled up
        # in context message after message.
        prompt_job = asyncio.to_thread(self.build_system_prompt)
        if recall:
            recall_job = asyncio.to_thread(
                self.lt_mem.retrieve_memory, recall_query(base, user_message), AUTO_RECALL
            )
            system_prompt, memories = await asyncio.gather(prompt_job, recall_job)
        else:
            system_prompt, memories = await prompt_job, None
        self._set_system_prompt(system_prompt)
        # This chat's copy only; shared memory keeps the plain prompt.
        base[0] = {
            "role": "system",
            "content": f"{system_prompt}\n\n{mode.note}" if mode.note else system_prompt,
        }
        recalled = ""
        if memories:
            recalled = f"\n\n[Context from your long-term memory, not from the user:\n{format_memories(memories)}]"

        # What the model sees: the user turn carries the recalled memories and
        # VOICE_REMINDER, on a copy, so what _finish() commits stays the
        # user's own words and neither piles up in the history.
        def context(*extra):
            first = {**turns[0], "content": turns[0]["content"] + recalled + VOICE_REMINDER}
            if images:
                first["images"] = list(images)
            return base + [first] + turns[1:] + list(extra)

        token = approvals.interactive.set(interactive)
        try:
            if mode.pipeline is not None:
                reply = strip_reasoning(await mode.pipeline(self, mode.model, context(), preview) or "")
                if not reply.strip():
                    return UNREACHABLE_REPLY
                return await self._finish(turns, reply, commit)
            return await self._tool_loop(mode, turns, context, preview, commit, interactive)
        except asyncio.CancelledError:
            # The user pressed stop. Keep a trace so the next message isn't
            # answered as if this one had never been sent.
            if commit:
                await self.str_mem.commit([turns[0], {"role": "assistant", "content": STOPPED_NOTE}])
            raise
        finally:
            approvals.interactive.reset(token)

    @staticmethod
    def _unbacked_promise(reply: str, turns: list, mode) -> bool:
        if "schedule" not in mode.functions or not PROMISE.search(reply):
            return False
        return not any(
            (call.get("function") or {}).get("name") == "schedule"
            for turn in turns for call in turn.get("tool_calls") or ()
        )

    async def _tool_loop(self, mode, turns, context, preview, commit, interactive) -> str:
        rounds = mode.rounds or self.max_iterations
        # Set once a promise has been sent back to be booked: (the reply the
        # user already has, the turns that are only the nudge).
        promised, nudge = None, []
        for _ in range(rounds):
            message = await self.call_model(mode.model, context(), tools=mode.schemas, preview=preview)
            if message is None:
                # Nothing is committed: an exchange that never got an answer
                # stays out of the context window instead of leaving a
                # half-finished turn behind for the next chat to trip on.
                print("[agent] Model unreachable — dropping the unfinished exchange.")
                return UNREACHABLE_REPLY

            # No tool calls means this is the actual reply to the user.
            if not message.tool_calls:
                reply = await self._finalize_reply(message, context(), mode.model, preview)
                if promised is not None:
                    # The booking round is over; the reply stays the one they saw.
                    return await self._finish(turns, promised, commit, drop=nudge)
                # Conversations only: a beat's log line ("I'll look again next
                # beat") is private, and its own directive covers bookings.
                if commit and self._unbacked_promise(reply, turns, mode):
                    print("[agent] Reply promises later action with nothing scheduled — nudging.")
                    promised = reply
                    nudge = [{"role": "assistant", "content": reply}, {"role": "user", "content": PROMISE_NUDGE}]
                    turns.extend(nudge)
                    preview = _Preview(None)  # the booking round is not shown
                    continue
                return await self._finish(turns, reply, commit)

            # The model's turn joins this chat's local exchange so that on the
            # next pass it can see the tool calls it just asked for.
            turn = message.model_dump(exclude_none=True)
            if "content" in turn:
                turn["content"] = strip_reasoning(turn["content"])
            turns.append(turn)
            calls = message.tool_calls
            first_id = preview.tools(calls, note=(turn.get("content") or "").strip())

            # In a live chat ask_user ends the turn with the question; the
            # other calls in the same turn still run first.
            asked = next((c for c in calls if c.function.name == "ask_user"), None) if interactive else None

            async def run(n, call):
                if call is asked:
                    content = ask_tool.ANSWER_WAITING
                else:
                    content = await asyncio.to_thread(
                        self.run_tool, call.function.name, call.function.arguments, mode.functions
                    )
                # Reported the moment this call finishes, not once the whole
                # turn has: a quick read_file's card (or an approval card)
                # doesn't wait behind a slow web_fetch it was batched with.
                preview.tool_result(first_id + n, call.function.name, content)
                self._announce_approval(content, preview, interactive)
                self._announce_show(content, preview, interactive)
                return content

            # Tools block on shells, pty waits and file IO — run them in worker
            # threads so /chat and /health keep answering while a long command
            # runs, and run a turn's calls together instead of one by one.
            # gather returns results in call order, so the tool turns still
            # line up with the calls that asked for them.
            results = await asyncio.gather(*(run(n, c) for n, c in enumerate(calls)))
            for call, content in zip(calls, results):
                turns.append({"role": "tool", "tool_name": call.function.name, "content": content})

            if asked is not None:
                arguments = asked.function.arguments or {}
                question = str(arguments.get("question") or "").strip() or "Which would you like?"
                options = ask_tool.clean_options(arguments.get("options"))
                preview.update(question)
                if options:
                    preview.emit({"type": "options", "options": options})
                return await self._finish(turns, question, commit, options=options, drop=nudge)

        # The cap ran out mid-task. Often the work is already done and the last
        # round was only a closing tool call (a memory write, a log), so the
        # model gets one tool-free turn to answer from what it has instead of
        # the exchange being thrown away. The nudge is not committed; the
        # reply closes the exchange as an assistant turn, so a bare tool
        # result never ends up last in memory.
        if promised is not None:
            return await self._finish(turns, promised, commit, drop=nudge)
        print(f"[agent] Hit the {rounds}-round cap — asking for a final answer.")
        message = await self.call_model(
            mode.model, context({"role": "user", "content": self.CAP_REACHED_NUDGE}), preview=preview,
        )
        reply = strip_reasoning(message.content or "") if message is not None else ""
        if not reply.strip():
            reply = f"Stopped after {rounds} rounds of tool calls without reaching an answer."
        return await self._finish(turns, reply, commit)

    @staticmethod
    def _announce_approval(result: str, preview: _Preview, interactive: bool):
        """A command came back waiting for the user's OK: show them the card."""
        if not interactive:
            return
        match = APPROVAL_ID.search(result)
        request = approvals.get(match[1]) if match else None
        if request:
            preview.emit({"type": "approval", **{k: request[k] for k in ("id", "command", "reason")}})

    @staticmethod
    def _announce_show(result: str, preview: _Preview, interactive: bool):
        """show_files opened something: tell the web client to show it. A live
        chat gets it in its own stream, so it opens on the device that asked;
        a heartbeat has no stream, so every open client gets it."""
        match = show_tool.SHOW_ID.search(result)
        entry = viewer.get(match[1]) if match else None
        if entry is None:
            return
        event = {"type": "show", **viewer.public(entry)}
        if interactive and preview.on_event is not None:
            preview.emit(event)
        else:
            outreach.broadcast(event)

    async def _finish(self, turns: list, reply: str, commit: bool = True,
                      options: list[str] | None = None, drop: list = ()) -> str:
        """Close the exchange with `reply`: commit it to memory in one piece
        and hand it back.

        Interim text on the tool-call turns ("let me check") is dropped from
        what is committed: it helped the model keep its thread during the
        exchange, the user has seen it in the chat, and the next exchange
        only needs the calls, their results and the reply. Tool results are
        trimmed on the way in (str_memory.compact). `drop` are turns that were
        only for the model (a promise sent back to be booked), left out."""
        turns[:] = [t for t in turns if not any(t is d for d in drop)]
        remembered = reply + (f"\n(Options offered: {' / '.join(options)})" if options else "")
        turns.append({"role": "assistant", "content": remembered})
        if commit:
            await self.str_mem.commit([
                {**turn, "content": ""}
                if turn.get("role") == "assistant" and turn.get("tool_calls") else turn
                for turn in turns
            ])
        return reply
