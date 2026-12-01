from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .agent import MAX_ITERATIONS_LIMIT, MIN_ITERATIONS
from .heartbeat import MAX_INTERVAL, MIN_INTERVAL


class ChatRequest(BaseModel):
    # Fields beyond the ones below are kept and handed to local extensions
    # (extensions.py), so an extension can take settings from its web half.
    model_config = ConfigDict(extra="allow")

    message: str
    # Names returned by POST /upload for files attached to this message.
    files: list[str] = []
    # Answer the last message again: the previous reply is dropped from the
    # conversation and the chat log first, and the message isn't logged twice.
    regenerate: bool = False
    # Leave no trace: nothing committed to the conversation, nothing logged.
    # For the eval harness (scripts/eval.py); tools still really run.
    ephemeral: bool = False


class MaxIterationsRequest(BaseModel):
    # Bounded here rather than in the endpoint so an out-of-range value comes
    # back as a 422 with a readable message instead of silently sticking.
    max_iterations: int = Field(ge=MIN_ITERATIONS, le=MAX_ITERATIONS_LIMIT)


class HousekeepingPromptRequest(BaseModel):
    # min_length keeps an empty box from turning the heartbeat into a beat that
    # sends the model nothing to act on.
    prompt: str = Field(min_length=1)


class ChatModeRequest(BaseModel):
    # The keys of Amadeus.modes, spelled out so a mode that does not exist
    # comes back as a 422 like every other bad setting.
    mode: Literal["full", "terminal", "research", "deepthink"]


class HeartbeatRequest(BaseModel):
    # Either or both; a field left out keeps its current value.
    interval_minutes: int | None = Field(default=None, ge=MIN_INTERVAL, le=MAX_INTERVAL)
    agent_can_adjust: bool | None = None


class HeartbeatAnswerRequest(BaseModel):
    # True applies the agent's pending request, False dismisses it.
    apply: bool


class FeedbackRequest(BaseModel):
    rating: Literal["up", "down"]
    # The reply being rated, and the message it answered.
    text: str = Field(min_length=1)
    prompt: str = ""
    note: str = ""


class MemoryTextRequest(BaseModel):
    text: str = Field(min_length=1)


class CoreMemoryRequest(BaseModel):
    # Empty is allowed: it clears core memory.
    text: str


class ApprovalDecision(BaseModel):
    approve: bool


class ApprovalModeRequest(BaseModel):
    # "ask": a card for each risky command; "auto": they run without asking.
    # Either or both; `stop_allow_all` ends an "Approve all" window early.
    mode: Literal["ask", "auto"] | None = None
    stop_allow_all: bool = False
