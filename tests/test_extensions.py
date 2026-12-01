"""Local extensions (extensions.py): loading, hooks, and failure isolation."""

import pytest

from amadeus_amth import extensions

GOOD = '''
SCHEMAS = [{"type": "function", "function": {"name": "hello", "description": "",
            "parameters": {"type": "object", "properties": {}, "required": []}}}]
FUNCTIONS = {"hello": lambda: "hi"}

def build_functions(agent):
    return {"whoami": lambda: f"agent={agent}"}

def prompt_section():
    return "Extension note."

def links():
    return [{"label": "Thing", "url": "https://example.test/"}]

def connections():
    return {"thing": True}

seen = []
def setup(agent):
    seen.append(agent)
'''


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(extensions, "LOADED", [])
    yield monkeypatch


def test_nothing_configured(fresh):
    fresh.delenv("AMADEUS_EXTENSIONS", raising=False)
    assert extensions.load() == []
    assert extensions.schemas() == [] and extensions.functions(None) == {}
    assert extensions.prompt_sections() == [] and extensions.links() == []


def test_hooks(fresh, tmp_path):
    (tmp_path / "good.py").write_text(GOOD)
    (tmp_path / "_private.py").write_text("raise RuntimeError('never imported')")
    fresh.setenv("AMADEUS_EXTENSIONS", str(tmp_path))

    assert [s["function"]["name"] for s in extensions.schemas()] == ["hello"]
    fns = extensions.functions("A")
    assert fns["hello"]() == "hi" and fns["whoami"]() == "agent=A"
    assert extensions.prompt_sections() == ["Extension note."]
    assert extensions.links() == [{"label": "Thing", "url": "https://example.test/"}]
    assert extensions.connections() == {"thing": True}
    extensions.setup("A")
    assert extensions.LOADED[0].seen == ["A"]


def test_broken_extension_is_skipped(fresh, tmp_path):
    (tmp_path / "broken.py").write_text("raise ImportError('nope')")
    good = tmp_path / "good.py"
    good.write_text(GOOD.replace("def links():\n    return", "def links():\n    1/0\n    return"))
    fresh.setenv("AMADEUS_EXTENSIONS", f"{tmp_path / 'broken.py'},{good},{tmp_path / 'missing.py'}")

    assert len(extensions.load()) == 1
    assert extensions.links() == []          # the raising hook falls back to its default
    assert extensions.prompt_sections() == ["Extension note."]
