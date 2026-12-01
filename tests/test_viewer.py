"""The viewer: show_files, what it may serve, and how a show reaches the client."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from amadeus_amth import chat_log, outreach, viewer
from amadeus_amth.tools import show_tool
from test_agent import FakeLongTerm, ScriptedClient, tool_call

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32


@pytest.fixture
def notes(workspace):
    week = workspace / "notes" / "DB" / "week7"
    week.mkdir(parents=True)
    (week / "lecture.md").write_text("# Week 7\n\nNormal forms: $R \\to S$\n\n![er](er.png)", encoding="utf-8")
    (week / "er.png").write_bytes(PNG)
    (week / "proof.tex").write_text("\\section{Proof} $a^2+b^2=c^2$", encoding="utf-8")
    (week / "talk.mp4").write_bytes(b"\0" * 64)
    (week / ".hidden").write_text("x", encoding="utf-8")
    return week


@pytest.fixture
def client(workspace):
    from amadeus_amth.app import app
    return TestClient(app)


def test_show_files_registers_paths_with_their_kinds(notes):
    result = show_tool.show_files(["notes/DB/week7/lecture.md", "notes/DB/week7/er.png"], title="Week 7 · DB")
    match = show_tool.SHOW_ID.search(result)
    assert match and "2 tab(s): lecture.md, er.png" in result
    entry = viewer.get(match[1])
    assert entry["title"] == "Week 7 · DB"
    assert [(i["name"], i["kind"]) for i in entry["items"]] == [("lecture.md", "markdown"), ("er.png", "image")]


def test_a_folder_shows_its_files_and_urls_pass_through(notes):
    result = show_tool.show_files(["notes/DB/week7", "https://example.com/cat.gif", "https://example.com/watch"])
    entry = viewer.get(show_tool.SHOW_ID.search(result)[1])
    kinds = {i["name"]: i["kind"] for i in entry["items"]}
    assert kinds == {
        "er.png": "image", "lecture.md": "markdown", "proof.tex": "latex", "talk.mp4": "video",
        "cat.gif": "image", "watch": "file",
    }
    assert ".hidden" not in kinds
    # A folder opens on its notes, then what they illustrate.
    assert list(kinds)[:4] == ["lecture.md", "proof.tex", "er.png", "talk.mp4"]
    public = viewer.public(entry)
    assert all("path" not in i for i in public["items"])  # no disk paths reach the browser
    assert public["items"][-2]["src"] == "https://example.com/cat.gif" and public["items"][-2]["external"]


def test_paths_outside_the_workspace_are_refused(notes, tmp_path, monkeypatch):
    outside = tmp_path / "secret.txt"
    outside.write_text("no", encoding="utf-8")
    result = show_tool.show_files([str(outside), "../../etc/passwd", "notes/missing.md"])
    assert result.startswith("Error: nothing could be shown")
    assert "outside the folders that can be shown" in result and "does not exist" in result

    # Partly good: the rest is still shown, and the skip is reported.
    result = show_tool.show_files(["notes/DB/week7/er.png", str(outside)])
    assert show_tool.SHOW_ID.search(result) and "Skipped:" in result

    # AMADEUS_SHOW_ROOTS opens another folder.
    monkeypatch.setenv("AMADEUS_SHOW_ROOTS", str(tmp_path))
    assert show_tool.SHOW_ID.search(show_tool.show_files([str(outside)]))


def test_routes_serve_only_what_was_shown(notes, client):
    show_id = show_tool.SHOW_ID.search(show_tool.show_files(["notes/DB/week7/lecture.md", "notes/DB/week7/er.png"]))[1]
    entry = client.get(f"/show/{show_id}").json()
    assert [i["src"] for i in entry["items"]] == [f"/show/{show_id}/0", f"/show/{show_id}/1"]

    text = client.get(f"/show/{show_id}/0")
    assert text.status_code == 200 and text.headers["content-type"].startswith("text/plain")
    assert "Week 7" in text.text
    image = client.get(f"/show/{show_id}/1")
    assert image.headers["content-type"] == "image/png" and image.content == PNG
    assert "attachment" in client.get(f"/show/{show_id}/1?download=1").headers["content-disposition"]

    # The image the note embeds by relative path, through the note.
    assert client.get(f"/show/{show_id}/0/asset", params={"path": "er.png"}).content == PNG
    # But not a way out of the folders, nor to non-media files.
    assert client.get(f"/show/{show_id}/0/asset", params={"path": "../../../../../../etc/hosts.png"}).status_code == 404
    assert client.get(f"/show/{show_id}/0/asset", params={"path": "proof.tex"}).status_code == 404

    assert client.get(f"/show/{show_id}/7").status_code == 404
    assert client.get("/show/deadbeef0000/0").status_code == 404


def test_video_supports_seeking(notes, client):
    show_id = show_tool.SHOW_ID.search(show_tool.show_files(["notes/DB/week7/talk.mp4"]))[1]
    r = client.get(f"/show/{show_id}/0", headers={"Range": "bytes=0-15"})
    assert r.status_code == 206 and len(r.content) == 16


def test_shown_ids_survive_in_the_chat_log(workspace):
    chat_log.append_log("Amadeus", "Here are your notes.", options=["More", "Done"], shown=["abc123", "def456"])
    turn = chat_log.read_log()[-1]
    assert turn["text"] == "Here are your notes."
    assert turn["shown"] == ["abc123", "def456"] and turn["options"] == ["More", "Done"]


def _agent(*turns):
    from amadeus_amth.agent import Amadeus
    bot = Amadeus(model="test-model", lt_mem=FakeLongTerm())
    bot.client = ScriptedClient(*turns)
    bot.str_mem.client = bot.client
    return bot


def test_a_chat_that_shows_files_streams_a_show_event(notes):
    bot = _agent([tool_call("show_files", paths=["notes/DB/week7/lecture.md"])], "Opened your week 7 notes.")
    events = []
    reply = asyncio.run(bot.chat("show me my week 7 DB notes", on_event=events.append, interactive=True))
    assert reply == "Opened your week 7 notes."
    shows = [e for e in events if e["type"] == "show"]
    assert len(shows) == 1 and shows[0]["items"][0]["name"] == "lecture.md"
    assert shows[0]["items"][0]["src"].startswith(f"/show/{shows[0]['id']}/")


def test_a_heartbeat_show_goes_to_every_open_client(notes):
    bot = _agent([tool_call("show_files", paths=["notes/DB/week7/er.png"])], "Put the diagram up.")

    async def run():
        queue = outreach.subscribe()
        try:
            await bot.chat("Heartbeat.", commit=False, recall=False)
            await asyncio.sleep(0)
            return queue.get_nowait()
        finally:
            outreach.unsubscribe(queue)

    event = asyncio.run(run())
    assert event["type"] == "show" and event["items"][0]["kind"] == "image"


def test_run_chat_logs_what_was_shown(notes, client, monkeypatch):
    from amadeus_amth import app as app_module
    bot = _agent([tool_call("show_files", paths=["notes/DB/week7/proof.tex"])], "Here's the proof.")
    monkeypatch.setattr(app_module.app.state, "agent", bot, raising=False)
    body = client.post("/chat", json={"message": "show me the proof"}).json()
    assert body["response"] == "Here's the proof." and len(body["shown"]) == 1
    turn = chat_log.read_log()[-1]
    assert turn["text"] == "Here's the proof." and turn["shown"] == body["shown"]
