"""Quick links, approval modes ("Approve all", Auto) and images pasted into the chat."""

import asyncio
import importlib

import pytest
from fastapi.testclient import TestClient

from amadeus_amth import agent as agent_module, app as app_module, approvals, quick_links, uploads
from amadeus_amth.tools import terminal_linux
from amadeus_amth.tools.terminal_linux import AccessLevel, TerminalError, check_command

from test_agent import make_agent  # noqa: F401  (fixture)

SAME_ORIGIN = {"Origin": "http://testserver"}


@pytest.fixture
def client(workspace):
    return TestClient(app_module.app)


@pytest.fixture
def ask_mode(workspace):
    """Approvals back to their defaults before and after each test."""
    approvals.set_mode("ask")
    approvals.stop_allow_all()
    yield
    approvals.set_mode("ask")
    approvals.stop_allow_all()


# ---- quick links ----

def test_quick_links_round_trip_and_persist(client):
    assert client.get("/quick-links").json() == {"links": []}
    links = [{"label": "  Git   Hub ", "url": "github.com"}, {"label": "Mail", "url": "https://mail.example.com/"}]
    r = client.put("/quick-links", json={"links": links}, headers=SAME_ORIGIN)
    assert r.status_code == 200
    saved = [{"label": "Git Hub", "url": "https://github.com"}, {"label": "Mail", "url": "https://mail.example.com/"}]
    assert r.json() == {"links": saved}
    assert quick_links.STATE_PATH.is_file()
    assert client.get("/quick-links").json() == {"links": saved}


@pytest.mark.parametrize("url", ["javascript:alert(1)", "ftp://files.example.com", "data:text/html,hi"])
def test_quick_links_refuse_non_web_urls(client, url):
    r = client.put("/quick-links", json={"links": [{"label": "x", "url": url}]}, headers=SAME_ORIGIN)
    assert r.status_code == 422
    assert client.get("/quick-links").json() == {"links": []}


def test_quick_links_skip_bad_entries_on_disk(workspace):
    quick_links.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    quick_links.STATE_PATH.write_text('[{"label": "ok", "url": "https://a.example"}, {"label": "", "url": "javascript:x"}]')
    assert quick_links.load() == [{"label": "ok", "url": "https://a.example"}]


# ---- approvals ----

def test_approve_all_clears_cards_and_waives_for_a_while(ask_mode):
    token = approvals.interactive.set(True)
    try:
        for command in ("rm -rf build", "git reset --hard"):
            with pytest.raises(TerminalError, match=terminal_linux.APPROVAL_MARK):
                check_command(command, AccessLevel.MEDIUM)
        assert len(approvals.pending()) == 2
        approved = approvals.approve_all()
        assert {a["command"] for a in approved} == {"rm -rf build", "git reset --hard"}
        assert approvals.pending() == [] and approvals.allow_all_until()
        check_command("pkill python", AccessLevel.MEDIUM)  # never asked about, still let by
        approvals.stop_allow_all()
        with pytest.raises(TerminalError, match=terminal_linux.APPROVAL_MARK):
            check_command("pkill python", AccessLevel.MEDIUM)
    finally:
        approvals.interactive.reset(token)


def test_auto_mode_runs_risky_commands_unasked_and_is_saved(ask_mode):
    approvals.set_mode("auto")
    check_command("rm -rf build", AccessLevel.MEDIUM)  # a heartbeat: no one to ask
    with pytest.raises(TerminalError, match="every access level"):
        check_command("rm -rf /", AccessLevel.UNRESTRICTED)  # still refused outright
    assert importlib.reload(approvals).mode() == "auto"


def test_approval_settings_endpoints(client, ask_mode, monkeypatch):
    monkeypatch.setattr(app_module, "settings_payload", lambda: {"approvals": {
        "mode": approvals.mode(), "allow_all_until": approvals.allow_all_until()}})
    r = client.post("/settings/approvals", json={"mode": "auto"}, headers=SAME_ORIGIN)
    assert r.json()["approvals"]["mode"] == "auto"
    assert client.post("/settings/approvals", json={"mode": "yolo"}, headers=SAME_ORIGIN).status_code == 422
    client.post("/settings/approvals", json={"mode": "ask"}, headers=SAME_ORIGIN)
    r = client.post("/approvals/all", headers=SAME_ORIGIN)
    assert r.status_code == 200 and r.json()["until"]
    r = client.post("/settings/approvals", json={"stop_allow_all": True}, headers=SAME_ORIGIN)
    assert r.json()["approvals"] == {"mode": "ask", "allow_all_until": None}


# ---- pasted images ----

def test_attached_images_are_shown_to_the_model(workspace, make_agent):  # noqa: F811
    uploads.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    (uploads.UPLOAD_DIR / "1-pasted.png").write_bytes(b"\x89PNG fake")
    (uploads.UPLOAD_DIR / "2-notes.txt").write_text("hello")
    files = ["1-pasted.png", "2-notes.txt", "../escape.png"]
    images = uploads.images(files)
    assert images == [str((uploads.UPLOAD_DIR / "1-pasted.png").resolve())]
    message = uploads.attach("what's this?", files)
    assert "uploads/1-pasted.png — it's included" in message and "hello" in message

    bot = make_agent("A cat.")
    asyncio.run(bot.chat(message, speak=False, images=images))
    first = bot.client.sent[0]
    assert next(m for m in first if m["role"] == "user").get("images") == images
    # Not committed: later requests don't carry the picture.
    assert not any(m.get("images") for m in bot.str_mem.memory)


def test_model_retry_drops_images(make_agent, monkeypatch):  # noqa: F811
    bot = make_agent()
    calls = []

    async def chat(model, messages, **kwargs):
        calls.append(messages)
        if len(calls) == 1:
            raise RuntimeError("model does not support images")
        bot_reply = agent_module.ollama.Message(role="assistant", content="ok")

        async def chunks():
            yield type("C", (), {"message": bot_reply})()
        return chunks()

    bot.client.chat = chat
    real_sleep = asyncio.sleep
    monkeypatch.setattr(agent_module.asyncio, "sleep", lambda s: real_sleep(0))
    reply = asyncio.run(bot.call_model("m", [{"role": "user", "content": "hi", "images": ["x.png"]}]))
    assert reply.content == "ok"
    assert "images" in calls[0][0] and "images" not in calls[1][0]
