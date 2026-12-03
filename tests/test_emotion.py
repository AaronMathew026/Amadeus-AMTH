"""The sidebar face: the emotion classifier and the sprites in web/lights.js."""

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from amadeus_amth import emotion

LIGHTS_JS = Path(emotion.__file__).parent / "web" / "lights.js"


def test_every_emotion_has_a_face_and_back():
    names = re.findall(r'^\s*E\("([^"]+)"', LIGHTS_JS.read_text(encoding="utf-8"), re.M)
    assert names == emotion.EMOTIONS
    assert emotion.DEFAULT_EMOTION in names
    assert f"byName.{emotion.DEFAULT_EMOTION}" in LIGHTS_JS.read_text(encoding="utf-8")


def test_prompt_lists_every_emotion_and_the_agent_hints():
    for name in emotion.EMOTIONS:
        assert name in emotion.PROMPT
    for name, hint in emotion.AGENT_EMOTIONS.items():
        assert f"{name} for {hint}" in emotion.PROMPT


@pytest.mark.parametrize("answer, expected", [
    ("Powered Up", "Powered Up"),
    ("poweredup", "Powered Up"),
    (" Alert.\n", "Alert"),
    ("Thinking", "Thinking"),
    ("Overjoyed", "Overjoyed"),
    ("in love", "In Love"),
    ("no idea", emotion.DEFAULT_EMOTION),
    ("", emotion.DEFAULT_EMOTION),
])
def test_match(answer, expected):
    assert emotion.match(answer) == expected


class FakeClient:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    async def chat(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return SimpleNamespace(message=SimpleNamespace(content=self.reply))


def test_classify_sends_the_prompt_and_reads_the_name(monkeypatch):
    fake = FakeClient(reply="Focused")
    monkeypatch.setattr(emotion, "client", fake)
    assert asyncio.run(emotion.classify("x" * 5000)) == "Focused"
    messages = fake.calls[0]["messages"]
    assert messages[0] == {"role": "system", "content": emotion.PROMPT}
    assert len(messages[1]["content"]) == emotion.MAX_CHARS


def test_classify_falls_back_when_the_model_fails(monkeypatch):
    monkeypatch.setattr(emotion, "client", FakeClient(error=RuntimeError("offline")))
    assert asyncio.run(emotion.classify("hello")) == emotion.DEFAULT_EMOTION
